import os, msal, requests, json, re
from flask import Flask, render_template, redirect, request, session, url_for, jsonify
from flask_session import Session
from werkzeug.middleware.proxy_fix import ProxyFix
from datetime import datetime, timedelta
import app_config
import g_sheet
from apscheduler.schedulers.background import BackgroundScheduler

CACHE_FILE = 'msal_cache.bin'  # Persistent cache file

app = Flask(__name__, template_folder="templates")
app.config.from_object(app_config)
Session(app)

app.secret_key = os.urandom(24)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

# -----------------------------
# Auth Routes
# -----------------------------
@app.route("/")
def index():
    if not session.get("user"):
        return redirect(url_for("login"))
    return redirect(url_for("dashboard"))

@app.route("/login")
def login():
    session["flow"] = _build_auth_code_flow(scopes=app_config.SCOPE)
    return redirect(session["flow"]["auth_uri"])

@app.route(app_config.REDIRECT_PATH)
def authorized():
    try:
        cache = _load_cache()
        result = _build_msal_app(cache=cache).acquire_token_by_auth_code_flow(
            session.get("flow", {}), request.args)
        if "error" in result:
            return render_template("auth_error.html", result=result)
        session["user"] = result.get("id_token_claims")
        _save_cache(cache)
    except ValueError:
        pass
    return redirect(url_for("index"))

@app.route("/logout")
def logout():
    session.clear()
    return redirect(
        app_config.AUTHORITY + "/oauth2/v2.0/logout" +
        "?post_logout_redirect_uri=" + url_for("index", _external=True)
    )

# -----------------------------
# Dashboard Routes
# -----------------------------
@app.route("/dashboard")
def dashboard():
    if not session.get("user"):
        return redirect(url_for("login"))
    
    chat_data = get_and_process_chat_data()
    return render_template("dashboard.html", 
                         user=session["user"], 
                         chat_data=chat_data)

@app.route("/api/refresh_data")
def refresh_data():
    if not session.get("user"):
        return jsonify({"error": "Not authenticated"}), 401
    
    chat_data = get_and_process_chat_data()
    return jsonify(chat_data)

# -----------------------------
# Main Data Fetching Logic
# -----------------------------
def get_and_process_chat_data():
    try:
        chat_id = app_config.CHAT_ID
        token = _get_token_from_cache(app_config.SCOPE)

        if not token:
            return {"error": "Session expired, please log in again", "data": []}
        if "access_token" not in token:
            return {"error": "Token retrieval failed", "data": []}

        headers = {'Authorization': 'Bearer ' + token['access_token']}
        url = f"https://graph.microsoft.com/v1.0/chats/{chat_id}/messages"
        response = requests.get(url, headers=headers)

        if response.status_code != 200:
            return {"error": f"API call failed: {response.status_code}", "data": []}

        messages_data = response.json()
        with open("messages_data.json", "w", encoding="utf-8") as f:
            json.dump(messages_data, f, ensure_ascii=False, indent=4)

        messages = messages_data.get('value', [])
        if not messages:
            return {"error": "No messages found", "data": []}

        processed_data = process_messages_for_dashboard(messages)

        # Write data to Google Sheet
        g_sheet.write_to_sheet(processed_data)

        return {
            "error": None,
            "data": processed_data,
            "total_messages": len(messages),
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

    except Exception as e:
        return {"error": str(e), "data": []}

# -----------------------------
# Message Processing Functions
# -----------------------------
def process_messages_for_dashboard(messages):
    message_list = []
    for msg in messages:
        from_data = msg.get('from', {})
        user_data = from_data.get('user', {})
        display_name = user_data.get('displayName', 'Unknown User')
        user_id = user_data.get('id', 'unknown')

        body = msg.get('body', {})
        content = body.get('content', '')
        clean_content = re.sub(r'<[^>]+>', '', content).strip()

        created_time_str         = msg.get('createdDateTime', '')
        if created_time_str:
            try:
                # Parse the ISO 8601 UTC timestamp
                utc_time = datetime.fromisoformat(created_time_str.replace('Z', '+00:00'))

                # Convert UTC to IST (UTC + 5 hours 30 minutes)
                ist_time = utc_time + timedelta(hours=5, minutes=30)

                # Save IST datetime and formatted strings
                timestamp = ist_time
                time_str = ist_time.strftime('%H:%M:%S')
                date_str = ist_time.strftime('%Y-%m-%d')
            except Exception as e:
                print(f"Error parsing time: {created_time_str} - {e}")
                continue
        else:
            continue


        content_lower = clean_content.lower()
        activity_type, extracted_time = None, None

        login_patterns = [
            r'login\s*time\s*:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'log\s*in\s*time\s*:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'login:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'log\s*in\s*at\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'logged?\s*in\s*at\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'logged?\s*in', r'log\s*in', r'login'
        ]
        logout_patterns = [
            r'logout\s*time\s*:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'logout:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'logged?\s*out\s*at\s*(\d{1,2}:?\d{0,2}\s*[ap]m)',
            r'logged?\s*out', r'logout'
        ]

        for pattern in login_patterns:
            match = re.search(pattern, content_lower)
            if match:
                activity_type = 'Login'
                if match.groups():
                    extracted_time = match.group(1)
                break

        if not activity_type:
            for pattern in logout_patterns:
                match = re.search(pattern, content_lower)
                if match:
                    activity_type = 'Logout'
                    if match.groups():
                        extracted_time = match.group(1)
                    break

        if 'login' in content_lower and 'logout' in content_lower:
            login_time_match = re.search(r'(?:login|log\s*in)(?:\s*time)?\s*:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)', content_lower)
            logout_time_match = re.search(r'logout(?:\s*time)?\s*:\s*(\d{1,2}:?\d{0,2}\s*[ap]m)', content_lower)
            if login_time_match and logout_time_match:
                message_list.append({
                    'display_name': display_name, 'user_id': user_id,
                    'activity_type': 'Login', 'date': date_str, 'time': time_str,
                    'timestamp': timestamp, 'message': clean_content,
                    'extracted_time': login_time_match.group(1)
                })
                message_list.append({
                    'display_name': display_name, 'user_id': user_id,
                    'activity_type': 'Logout', 'date': date_str, 'time': time_str,
                    'timestamp': timestamp, 'message': clean_content,
                    'extracted_time': logout_time_match.group(1)
                })
                continue

        if activity_type:
            message_list.append({
                'display_name': display_name, 'user_id': user_id,
                'activity_type': activity_type, 'date': date_str,
                'time': extracted_time if extracted_time else time_str,
                'timestamp': timestamp, 'message': clean_content,
                'extracted_time': extracted_time
            })

    return create_user_summary(message_list)


def create_user_summary(message_list):
    from datetime import datetime

    # Today's date (no timezone conversion)
    today_str = datetime.now().strftime('%Y-%m-%d')

    user_summary = {}
    for msg in message_list:
        uid = msg['user_id']
        if uid not in user_summary:
            user_summary[uid] = {
                'display_name': msg['display_name'],
                'activities': []
            }
        user_summary[uid]['activities'].append(msg)

    logged_in_today = []
    not_logged_in_today = []

    for uid, udata in user_summary.items():
        activities = sorted(udata['activities'], key=lambda x: x['timestamp'])

        # Check if user has any activity today
        has_activity_today = any(act['date'] == today_str for act in activities)

        if has_activity_today:
            # Filter today's activities
            today_activities = [act for act in activities if act['date'] == today_str]
            login_times = []
            logout_times = []

            for act in today_activities:
                act_time = act['timestamp'].strftime('%I:%M %p')  # no conversion

                if act['activity_type'] == 'Login':
                    login_times.append(act_time)
                elif act['activity_type'] == 'Logout':
                    logout_times.append(act_time)

            logged_in_today.append({
                'display_name': udata['display_name'],
                'user_id': uid,
                'date': today_str,
                'login_times': login_times,
                'logout_times': logout_times,
                'total_logins': len(login_times),
                'total_logouts': len(logout_times)
            })
        else:
            last_activity_date = max(act['date'] for act in activities) if activities else 'Never'
            not_logged_in_today.append({
                'display_name': udata['display_name'],
                'user_id': uid,
                'last_activity_date': last_activity_date
            })

    return {
        'logged_in_today': sorted(logged_in_today, key=lambda x: x['display_name']),
        'not_logged_in_today': sorted(not_logged_in_today, key=lambda x: x['display_name']),
        'today_date': today_str
    }


def extract_activity_and_time(content):
    """Extract login/logout activity and time from message content"""
    content_lower = content.lower()
    
    # Login patterns
    login_patterns = [
        r'logged\s+in\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'login\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'signed\s+in\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'joined\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'entered\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))'
    ]
    
    # Logout patterns
    logout_patterns = [
        r'logged\s+out\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'logout\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'signed\s+out\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'left\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))',
        r'exited\s+at\s+(\d{1,2}:\d{2}\s*(?:am|pm))'
    ]
    
    # Check for login
    for pattern in login_patterns:
        match = re.search(pattern, content_lower)
        if match:
            return 'Login', match.group(1)
    
    # Check for logout
    for pattern in logout_patterns:
        match = re.search(pattern, content_lower)
        if match:
            return 'Logout', match.group(1)
    
    return None, None

def extract_time_from_string(time_str):
    """Extract and format time from string"""
    if not time_str:
        return None
    
    time_formats = ['%I:%M %p', '%I:%M%p', '%I%p', '%H:%M']
    
    for fmt in time_formats:
        try:
            time_obj = datetime.strptime(time_str.strip(), fmt)
            return time_obj.strftime('%I:%M %p').lower()
        except ValueError:
            continue
    
    return time_str

def process_messages_for_two_tab_dashboard(messages):
    """
    Process messages for two-tab dashboard:
    1. Users who logged in today
    2. Users who didn't log in today
    """
    from datetime import datetime, date
    
    # Get today's date
    today = date.today()
    today_str = today.strftime("%Y-%m-%d")
    
    # Process all messages to get user activities
    message_list = []
    all_users = set()  # Track all users mentioned in messages
    
    for msg in messages:
        display_name = msg.get('from', {}).get('user', {}).get('displayName', 'Unknown User')
        user_id = msg.get('from', {}).get('user', {}).get('id', 'unknown')
        all_users.add((user_id, display_name))
        
        content = msg.get('body', {}).get('content', '')
        timestamp_str = msg.get('createdDateTime', '')
        
        if not content or not timestamp_str:
            continue
            
        # Parse timestamp
        try:
            timestamp = datetime.fromisoformat(timestamp_str.replace('Z', '+00:00'))
            date_str = timestamp.strftime("%Y-%m-%d")
        except:
            continue
            
        # Clean content and extract activity
        clean_content = re.sub(r'<[^>]+>', '', content).strip()
        activity_type, time_str = extract_activity_and_time(clean_content)
        
        if activity_type and date_str == today_str:  # Only today's activities
            # Convert timestamp to IST for display
            import pytz
            ist = pytz.timezone('Asia/Kolkata')
            ist_timestamp = timestamp.astimezone(ist)
            ist_time_formatted = ist_timestamp.strftime('%I:%M %p')
            
            # Use extracted time from message if available, otherwise use IST timestamp
            extracted_time = extract_time_from_string(time_str) if time_str else None
            display_time = extracted_time if extracted_time else ist_time_formatted
            
            message_list.append({
                'display_name': display_name,
                'user_id': user_id,
                'activity_type': activity_type,
                'time': display_time,
                'timestamp': timestamp,
                'ist_time': ist_time_formatted,
                'message': clean_content
            })
    
    # Group activities by user
    user_activities = {}
    users_logged_today = set()
    
    for msg in message_list:
        uid = msg['user_id']
        users_logged_today.add(uid)
        
        if uid not in user_activities:
            user_activities[uid] = {
                'display_name': msg['display_name'],
                'activities': []
            }
        user_activities[uid]['activities'].append(msg)
    
    # Create logged in today list
    logged_in_today = []
    for uid, data in user_activities.items():
        activities = sorted(data['activities'], key=lambda x: x['timestamp'])
        
        # Get first login and last logout for today
        first_login = None
        last_logout = None
        
        for activity in activities:
            if activity['activity_type'] == 'Login' and not first_login:
                first_login = activity['time']
            elif activity['activity_type'] == 'Logout':
                last_logout = activity['time']
        
        logged_in_today.append({
            'display_name': data['display_name'],
            'user_id': uid,
            'first_login': first_login,
            'last_logout': last_logout,
            'total_activities': len(activities)
        })
    
    # Create not logged in today list
    not_logged_today = []
    for user_id, display_name in all_users:
        if user_id not in users_logged_today:
            not_logged_today.append({
                'display_name': display_name,
                'user_id': user_id
            })
    
    return {
        'logged_in_today': sorted(logged_in_today, key=lambda x: x['display_name']),
        'not_logged_today': sorted(not_logged_today, key=lambda x: x['display_name']),
        'today_date': today_str
    }

# -----------------------------
# Weekly Dashboard
# -----------------------------
def _aggregate_weekly_data(data):
    weekly_summary = {}
    for record in data:
        user_name = record.get('Display Name')
        if not user_name:
            continue

        if user_name not in weekly_summary:
            weekly_summary[user_name] = {
                'display_name': user_name,
                'total_logins': 0,
                'total_logouts': 0,
                'days_active': set()
            }

        try:
            logins = int(record.get('Total Logins', 0))
            logouts = int(record.get('Total Logouts', 0))
        except (ValueError, TypeError):
            logins = 0
            logouts = 0

        weekly_summary[user_name]['total_logins'] += logins
        weekly_summary[user_name]['total_logouts'] += logouts
        weekly_summary[user_name]['days_active'].add(record.get('Date'))

    for user_name in weekly_summary:
        weekly_summary[user_name]['days_active_count'] = len(weekly_summary[user_name]['days_active'])
        del weekly_summary[user_name]['days_active']

    return sorted(list(weekly_summary.values()), key=lambda x: x['display_name'])

@app.route("/weekly_dashboard")
def weekly_dashboard():
    if not session.get("user"):
        return redirect(url_for("login"))

    last_7_days_data = g_sheet.read_last_7_days_data()
    weekly_summary = _aggregate_weekly_data(last_7_days_data)

    return render_template("weekly_dashboard.html",
                         user=session["user"],
                         weekly_summary=weekly_summary,
                         today_date=datetime.now().strftime('%Y-%m-%d'))


# -----------------------------
# Token Cache Persistence
# -----------------------------
def _load_cache():
    cache = msal.SerializableTokenCache()
    if os.path.exists(CACHE_FILE):
        cache.deserialize(open(CACHE_FILE, 'r').read())
    return cache

def _save_cache(cache):
    if cache.has_state_changed:
        with open(CACHE_FILE, 'w') as f:
            f.write(cache.serialize())

def _build_msal_app(cache=None, authority=None):
    return msal.ConfidentialClientApplication(
        app_config.CLIENT_ID,
        authority=authority or app_config.AUTHORITY,
        client_credential=app_config.CLIENT_SECRET,
        token_cache=cache
    )

def _build_auth_code_flow(authority=None, scopes=None):
    return _build_msal_app(authority=authority).initiate_auth_code_flow(
        scopes or [],
        redirect_uri=url_for("authorized", _external=True)
    )

def _get_token_from_cache(scope=None):
    cache = _load_cache()
    cca = _build_msal_app(cache=cache)
    accounts = cca.get_accounts()
    if accounts:
        result = cca.acquire_token_silent(scope, account=accounts[0])
        _save_cache(cache)
        return result
    return None

if __name__ == "__main__":
    scheduler = BackgroundScheduler()
    scheduler.add_job(func=get_and_process_chat_data, trigger="interval", days=1)
    scheduler.start()
    app.run(debug=True, host="localhost", port=5000,use_reloader=False)
