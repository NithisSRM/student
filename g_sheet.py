import gspread
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
import os
import pandas as pd
from datetime import datetime
import app_config

# If modifying these scopes, delete the file token.json.
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']

def get_gspread_client():
    """Shows basic usage of the Sheets API.
    Prints values from a sample spreadsheet.
    """
    creds = None
    # The file token.json stores the user's access and refresh tokens, and is
    # created automatically when the authorization flow completes for the first
    # time.
    if os.path.exists('google_token.json'):
        creds = Credentials.from_authorized_user_file('google_token.json', SCOPES)
    # If there are no (valid) credentials available, let the user log in.
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                'google_credentials.json', SCOPES)
            creds = flow.run_local_server(port=0)
        # Save the credentials for the next run
        with open('google_token.json', 'w') as token:
            token.write(creds.to_json())

    return gspread.authorize(creds)

def write_to_sheet(data):
    """
    Writes data to a new sheet in the Google Sheet specified by app_config.GOOGLE_SHEET_ID.
    The sheet is named after the current month and year.
    """
    try:
        client = get_gspread_client()
        spreadsheet = client.open_by_key(app_config.GOOGLE_SHEET_ID)

        now = datetime.now()
        sheet_name = now.strftime('%B %Y')

        try:
            worksheet = spreadsheet.worksheet(sheet_name)
            # Check if sheet is empty to decide whether to write headers
            if not worksheet.get_all_values():
                headers = ["Date", "Display Name", "User ID", "Login Times", "Logout Times", "Total Logins", "Total Logouts", "Status"]
                worksheet.append_row(headers)
        except gspread.WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(title=sheet_name, rows="1000", cols="20")
            headers = ["Date", "Display Name", "User ID", "Login Times", "Logout Times", "Total Logins", "Total Logouts", "Status"]
            worksheet.append_row(headers)

        # Prepare data for writing
        logged_in_today = data.get('logged_in_today', [])
        not_logged_in_today = data.get('not_logged_in_today', [])
        today_date = data.get('today_date', now.strftime('%Y-%m-%d'))

        # Create a list of rows to append
        rows_to_append = []
        for user in logged_in_today:
            rows_to_append.append([
                today_date,
                user['display_name'],
                user['user_id'],
                ', '.join(user['login_times']),
                ', '.join(user['logout_times']),
                user['total_logins'],
                user['total_logouts'],
                'Logged In'
            ])

        for user in not_logged_in_today:
            rows_to_append.append([
                today_date,
                user['display_name'],
                user['user_id'],
                '',
                '',
                0,
                0,
                'Not Logged In'
            ])

        if rows_to_append:
            worksheet.append_rows(rows_to_append)

        print(f"Data written to sheet '{sheet_name}' successfully.")

    except Exception as e:
        print(f"An error occurred: {e}")
