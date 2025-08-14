import gspread
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
import os
import pandas as pd
from datetime import datetime, timedelta
import app_config

# If modifying these scopes, delete the file token.json.
SCOPES = ['https://www.googleapis.com/auth/spreadsheets', 'https://www.googleapis.com/auth/drive']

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
    Writes data to a Google Sheet named after the current month and year.
    Creates the spreadsheet if it doesn't exist.
    """
    try:
        client = get_gspread_client()
        now = datetime.now()
        spreadsheet_name = now.strftime('%b_%Y')  # e.g., Aug_2025
        worksheet_name = 'Daily Activity'

        try:
            spreadsheet = client.open(spreadsheet_name)
        except gspread.SpreadsheetNotFound:
            spreadsheet = client.create(spreadsheet_name)

        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
            if not worksheet.get_all_values(): # It exists but is empty
                headers = ["Date", "Display Name", "User ID", "Login Times", "Logout Times", "Total Logins", "Total Logouts", "Status"]
                worksheet.append_row(headers)
        except gspread.WorksheetNotFound:
            # It doesn't exist, so create it and add headers
            worksheet = spreadsheet.add_worksheet(title=worksheet_name, rows="1000", cols="20")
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

        print(f"Data written to sheet '{worksheet_name}' in spreadsheet '{spreadsheet_name}' successfully.")

    except Exception as e:
        print(f"An error occurred: {e}")


def read_last_7_days_data():
    """
    Reads data from the last 7 days from the relevant monthly Google Sheets.
    """
    try:
        client = get_gspread_client()
        today = datetime.now()
        seven_days_ago = today - timedelta(days=7)

        # Determine the spreadsheets to read from
        months_to_check = set()
        for i in range(8):  # Check today and the last 7 days
            date_to_check = today - timedelta(days=i)
            months_to_check.add(date_to_check.strftime('%b_%Y'))

        all_data = []
        for spreadsheet_name in months_to_check:
            try:
                spreadsheet = client.open(spreadsheet_name)
                worksheet = spreadsheet.worksheet('Daily Activity')
                all_data.extend(worksheet.get_all_records())
            except (gspread.SpreadsheetNotFound, gspread.WorksheetNotFound):
                # If the sheet or worksheet for a month doesn't exist, just skip it
                continue

        # Filter the data for the last 7 days
        last_7_days_data = []
        for record in all_data:
            try:
                record_date_str = record.get('Date')
                if record_date_str:
                    record_date = datetime.strptime(record_date_str, '%Y-%m-%d')
                    if seven_days_ago.date() <= record_date.date() <= today.date():
                        last_7_days_data.append(record)
            except (ValueError, TypeError):
                # Handle cases where the date format is wrong or the 'Date' key is missing
                continue

        return last_7_days_data
    except Exception as e:
        print(f"An error occurred while reading sheet data: {e}")
        return []
