# Discord Part-Time Work Tracker

A Discord slash-command bot that tracks check-in/check-out time and calculates earnings at IDR 5,000/hour.

## Commands
- `/start` — check in
- `/end` — check out and calculate the session's earnings
- `/status` — see whether you are checked in and your estimated earnings
- `/today` — today's total hours and earnings
- `/summary` — this month's total hours and earnings
- `/history` — your 10 most recent sessions

## Setup
1. Create an application and bot at https://discord.com/developers/applications.
2. In **Bot**, create/reset the token. Keep it private; never share it in chat or upload it publicly.
3. In **OAuth2 > URL Generator**, select `bot` and `applications.commands`. Give it permission to send messages. Open the generated URL and add the bot to your server.
4. Copy `.env.example` to `.env` and add your bot token.
5. Install Python 3.10+ and run:

   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   python bot.py
   ```

6. In Discord, wait for slash commands to appear. The first global command sync can take a little while.

## Optional restrictions
- Set `ATTENDANCE_CHANNEL_ID` to the ID of your attendance channel. Enable Developer Mode in Discord, right-click the channel, and choose **Copy Channel ID**.
- Set `ALLOWED_USER_ID` to your Discord user ID to make the tracker private to you. Enable Developer Mode, right-click your profile, and choose **Copy User ID**.

## 24/7 hosting
To keep the bot online when your computer is off, deploy this project to an always-on Python worker or VPS. Make sure the host provides persistent storage for `attendance.db`; otherwise attendance history can be lost on redeploy/restart. Add the `.env` values as environment variables in the hosting dashboard rather than uploading your real `.env` file.

## Notes
- Times are recorded in `Asia/Jakarta`.
- Earnings are calculated by the exact number of seconds worked and rounded to the nearest whole rupiah.
- A session that crosses midnight is counted in the day/month in which it started.
- If the bot is offline, slash commands will not respond. The SQLite database persists records only if the host's disk is persistent.


## Updated pay calculation
The default rate is Rp5,000 per person per hour. `/start` accepts a `people` number (defaults to 1), and `/end` calculates the session pay. To add a completed session, use `/manual` with date `YYYY-MM-DD`, start/end times `HH:MM` (24-hour), and the number of people. Example: `/manual date:2026-12-18 start_time:09:23 end_time:13:32 people:4` records Rp83,000.

The bot automatically adds the new database columns on startup and keeps existing work-session records and previously saved earnings. Keep your `.env` file and `attendance.db` in the same project folder as `bot.py`.
