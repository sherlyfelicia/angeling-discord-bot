import os
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
RATE_PER_HOUR = int(os.getenv("RATE_PER_HOUR", "5000"))
TIMEZONE_NAME = os.getenv("TIMEZONE", "Asia/Jakarta")
ATTENDANCE_CHANNEL_ID = int(os.getenv("ATTENDANCE_CHANNEL_ID", "0"))
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "attendance.db")

TZ = ZoneInfo(TIMEZONE_NAME)


def connect_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with connect_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS work_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_seconds INTEGER,
                earnings INTEGER
            )
        """)
        # Safe migration: add the new per-person fields without deleting old records.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(work_sessions)")}
        if "people_count" not in columns:
            conn.execute("ALTER TABLE work_sessions ADD COLUMN people_count INTEGER NOT NULL DEFAULT 1")
        if "rate_per_person_hour" not in columns:
            conn.execute(f"ALTER TABLE work_sessions ADD COLUMN rate_per_person_hour INTEGER NOT NULL DEFAULT {RATE_PER_HOUR}")
        # Periods belonging to the same shift share a group_id.
        if "group_id" not in columns:
            conn.execute("ALTER TABLE work_sessions ADD COLUMN group_id INTEGER")


def now_local():
    return datetime.now(TZ)


def format_duration(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes = remainder // 60
    return f"{hours}h {minutes}m"


def calculate_earnings(seconds, people_count=1, rate=None):
    # Rp5,000 per person per hour by default; round to the nearest rupiah.
    hourly_rate = RATE_PER_HOUR if rate is None else rate
    return round((seconds / 3600) * people_count * hourly_rate)


def money(amount):
    return f"Rp{amount:,.0f}".replace(",", ".")


def command_allowed(interaction: discord.Interaction) -> bool:
    if ALLOWED_USER_ID and interaction.user.id != ALLOWED_USER_ID:
        return False
    if ATTENDANCE_CHANNEL_ID and interaction.channel_id != ATTENDANCE_CHANNEL_ID:
        return False
    return True


async def check_access(interaction: discord.Interaction) -> bool:
    if not command_allowed(interaction):
        await interaction.response.send_message(
            "You are not allowed to use this command here.", ephemeral=True
        )
        return False
    return True


intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    init_db()
    try:
        synced = await bot.tree.sync()
        print(f"Logged in as {bot.user}. Synced {len(synced)} slash commands.")
    except Exception as exc:
        print(f"Command sync failed: {exc}")


@bot.tree.command(name="start", description="Check in and start your work timer.")
async def start(interaction: discord.Interaction, people: app_commands.Range[int, 1, 100] = 1):
    if not await check_access(interaction):
        return

    user_id = str(interaction.user.id)
    started = now_local()

    with connect_db() as conn:
        active = conn.execute(
            "SELECT id FROM work_sessions WHERE user_id = ? AND ended_at IS NULL",
            (user_id,),
        ).fetchone()

        if active:
            await interaction.response.send_message(
                "You're already checked in. Use `/end` when you finish.",
                ephemeral=True,
            )
            return

        conn.execute(
            """INSERT INTO work_sessions
               (user_id, started_at, people_count, rate_per_person_hour)
               VALUES (?, ?, ?, ?)""",
            (user_id, started.isoformat(), people, RATE_PER_HOUR),
        )

    await interaction.response.send_message(
        f"🟢 **Checked in!**\nStart time: **{started:%d %b %Y, %H:%M} WIB**\n"
        f"People: **{people}**\nRate: **{money(RATE_PER_HOUR)} per person/hour**\n"
        "Use `/end` when you're finished.",
    )


async def change_people(interaction: discord.Interaction, change: int):
    """Close the current period and start a new one with the updated people count."""
    if not await check_access(interaction):
        return

    user_id = str(interaction.user.id)
    changed = now_local()

    with connect_db() as conn:
        active = conn.execute(
            """SELECT id, group_id, started_at, people_count, rate_per_person_hour
               FROM work_sessions
               WHERE user_id = ? AND ended_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (user_id,),
        ).fetchone()

        if not active:
            await interaction.response.send_message(
                "You aren't checked in right now. Use `/start` first.",
                ephemeral=True,
            )
            return

        old_people = active["people_count"] or 1
        new_people = old_people + change
        if not 1 <= new_people <= 100:
            await interaction.response.send_message(
                f"People must stay between 1 and 100 (currently {old_people}). "
                "If everyone has finished, use `/end`.",
                ephemeral=True,
            )
            return

        started = datetime.fromisoformat(active["started_at"])
        rate = active["rate_per_person_hour"] or RATE_PER_HOUR

        if f"{started:%Y-%m-%d %H:%M}" == f"{changed:%Y-%m-%d %H:%M}":
            # Changed within the same minute: just correct the count, so /edit
            # never sees two periods with the same start time.
            conn.execute(
                "UPDATE work_sessions SET people_count = ? WHERE id = ?",
                (new_people, active["id"]),
            )
        else:
            seconds = max(0, int((changed - started).total_seconds()))
            conn.execute(
                """UPDATE work_sessions
                   SET ended_at = ?, duration_seconds = ?, earnings = ?
                   WHERE id = ?""",
                (changed.isoformat(), seconds,
                 calculate_earnings(seconds, old_people, rate), active["id"]),
            )
            conn.execute(
                """INSERT INTO work_sessions
                   (user_id, started_at, people_count, rate_per_person_hour, group_id)
                   VALUES (?, ?, ?, ?, ?)""",
                (user_id, changed.isoformat(), new_people, rate,
                 active["group_id"] or active["id"]),
            )

    await interaction.response.send_message(
        f"👥 **People updated: {old_people} → {new_people}**\n"
        f"Time: **{changed:%H:%M} WIB**\n"
        "Your timer is still running. Use `/end` when everyone finishes."
    )


@bot.tree.command(name="add_people", description="Add people to your current session.")
@app_commands.describe(people="How many people joined")
async def add_people(interaction: discord.Interaction, people: app_commands.Range[int, 1, 100] = 1):
    await change_people(interaction, people)


@bot.tree.command(name="remove_people", description="Remove people who left your current session.")
@app_commands.describe(people="How many people left")
async def remove_people(interaction: discord.Interaction, people: app_commands.Range[int, 1, 100] = 1):
    await change_people(interaction, -people)


@bot.tree.command(name="end", description="Check out and calculate your earnings.")
async def end(interaction: discord.Interaction):
    if not await check_access(interaction):
        return

    user_id = str(interaction.user.id)
    ended = now_local()

    with connect_db() as conn:
        active = conn.execute(
            """SELECT id, group_id, started_at, people_count, rate_per_person_hour FROM work_sessions
               WHERE user_id = ? AND ended_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (user_id,),
        ).fetchone()

        if not active:
            await interaction.response.send_message(
                "You aren't checked in right now. Use `/start` first.",
                ephemeral=True,
            )
            return

        started = datetime.fromisoformat(active["started_at"])
        seconds = max(0, int((ended - started).total_seconds()))
        people = active["people_count"] or 1
        rate = active["rate_per_person_hour"] or RATE_PER_HOUR
        earnings = calculate_earnings(seconds, people, rate)

        conn.execute(
            """UPDATE work_sessions
               SET ended_at = ?, duration_seconds = ?, earnings = ?
               WHERE id = ?""",
            (ended.isoformat(), seconds, earnings, active["id"]),
        )

        group_id = active["group_id"] or active["id"]
        periods = conn.execute(
            """SELECT started_at, ended_at, duration_seconds, earnings, people_count, rate_per_person_hour
               FROM work_sessions
               WHERE user_id = ? AND (id = ? OR group_id = ?)
               ORDER BY id""",
            (user_id, group_id, group_id),
        ).fetchall()

    if len(periods) > 1:
        lines = []
        for p in periods:
            p_start = datetime.fromisoformat(p["started_at"])
            p_end = datetime.fromisoformat(p["ended_at"])
            lines.append(
                f"• {p_start:%H:%M}–{p_end:%H:%M} — {p['people_count']} people × "
                f"{format_duration(p['duration_seconds'])} × {money(p['rate_per_person_hour'])} "
                f"= **{money(p['earnings'])}**"
            )
        first = datetime.fromisoformat(periods[0]["started_at"])
        await interaction.response.send_message(
            f"🔴 **Checked out!**\n"
            f"Start: **{first:%d %b %Y, %H:%M} WIB**\n"
            f"End: **{ended:%d %b %Y, %H:%M} WIB**\n"
            f"Working time: **{format_duration(sum(p['duration_seconds'] for p in periods))}**\n"
            + "\n".join(lines)
            + f"\n**Total earnings: {money(sum(p['earnings'] for p in periods))}**"
        )
        return

    await interaction.response.send_message(
        f"🔴 **Checked out!**\n"
        f"Start: **{started:%d %b %Y, %H:%M} WIB**\n"
        f"End: **{ended:%d %b %Y, %H:%M} WIB**\n"
        f"Working time: **{format_duration(seconds)}**\n"
        f"People: **{people}**\n"
        f"Rate: **{money(rate)} per person/hour**\n"
        f"**Earnings: {money(earnings)}**"
    )


@bot.tree.command(name="manual", description="Record a work session you already completed.")
@app_commands.describe(date="Date in YYYY-MM-DD format", start_time="Start time in 24-hour HH:MM format", end_time="End time in 24-hour HH:MM format", people="Number of people worked for")
async def manual(interaction: discord.Interaction, date: str, start_time: str, end_time: str, people: app_commands.Range[int, 1, 100]):
    if not await check_access(interaction):
        return
    try:
        started = datetime.strptime(f"{date} {start_time}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        ended = datetime.strptime(f"{date} {end_time}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        if ended <= started:
            raise ValueError("End time must be later than start time on the same date.")
    except ValueError as exc:
        await interaction.response.send_message(
            f"Invalid date/time: {exc}\nUse date YYYY-MM-DD and times HH:MM (24-hour).",
            ephemeral=True,
        )
        return
    seconds = int((ended - started).total_seconds())
    earnings = calculate_earnings(seconds, people, RATE_PER_HOUR)
    with connect_db() as conn:
        conn.execute(
            """INSERT INTO work_sessions
               (user_id, started_at, ended_at, duration_seconds, earnings, people_count, rate_per_person_hour)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (str(interaction.user.id), started.isoformat(), ended.isoformat(), seconds, earnings, people, RATE_PER_HOUR),
        )
    await interaction.response.send_message(
        f"📝 **Past work session recorded!**\nDate: **{started:%d %b %Y}**\n"
        f"Time: **{start_time}–{end_time} WIB**\nDuration: **{format_duration(seconds)}**\n"
        f"People: **{people}**\nRate: **{money(RATE_PER_HOUR)} per person/hour**\n"
        f"**Earnings: {money(earnings)}**"
    )



@bot.tree.command(name="edit", description="Correct an existing work session.")
@app_commands.describe(
    date="Session date in YYYY-MM-DD format",
    start_time="Original starting time in HH:MM format",
    people="Correct number of people"
)
async def edit(
    interaction: discord.Interaction,
    date: str,
    start_time: str,
    people: app_commands.Range[int, 1, 100]
):
    if not await check_access(interaction):
        return

    await interaction.response.defer(ephemeral=True)

    try:
        datetime.strptime(date, "%Y-%m-%d")
        datetime.strptime(start_time, "%H:%M")
    except ValueError:
        await interaction.followup.send(
            "Invalid date or time. Use YYYY-MM-DD and HH:MM.",
            ephemeral=True
        )
        return

    with connect_db() as conn:
        rows = conn.execute(
            """SELECT id, duration_seconds, ended_at
               FROM work_sessions
               WHERE user_id = ?
               AND substr(replace(started_at, 'T', ' '), 1, 16) = ?
               ORDER BY id DESC""",
            (
                str(interaction.user.id),
                f"{date} {start_time}"
            )
        ).fetchall()

        if len(rows) == 0:
            await interaction.followup.send(
                "I couldn't find that work session.",
                ephemeral=True
            )
            return

        if len(rows) > 1:
            await interaction.followup.send(
                "More than one session matches. Please contact support before editing.",
                ephemeral=True
            )
            return

        session = rows[0]

        if session["ended_at"] is None or session["duration_seconds"] is None:
            await interaction.followup.send(
                "You can only edit completed work sessions.",
                ephemeral=True
            )
            return

        earnings = calculate_earnings(
            session["duration_seconds"],
            people,
            RATE_PER_HOUR
        )

        conn.execute(
            """UPDATE work_sessions
               SET people_count = ?,
                   rate_per_person_hour = ?,
                   earnings = ?
               WHERE id = ? AND user_id = ?""",
            (
                people,
                RATE_PER_HOUR,
                earnings,
                session["id"],
                str(interaction.user.id)
            )
        )

    await interaction.followup.send(
        f"Work session successfully updated!\n"
        f"Date: **{date}**\n"
        f"Start time: **{start_time}**\n"
        f"People: **{people}**\n"
        f"Duration: **{session['duration_seconds'] // 3600}h "
        f"{(session['duration_seconds'] % 3600) // 60}m**\n"
        f"Updated earnings: **Rp{earnings:,.0f}**",
        ephemeral=True
    )

@bot.tree.command(name="edit_start", description="Correct the check-in time of your current session.")
@app_commands.describe(new_time="Actual check-in time in 24-hour HH:MM format")
async def edit_start(interaction: discord.Interaction, new_time: str):
    if not await check_access(interaction):
        return

    user_id = str(interaction.user.id)

    async def reply(message):
        await interaction.response.send_message(message, ephemeral=True)

    try:
        clock = datetime.strptime(new_time, "%H:%M")
    except ValueError:
        await reply("Invalid time. Use 24-hour HH:MM, for example 09:00.")
        return

    with connect_db() as conn:
        active = conn.execute(
            """SELECT id, group_id FROM work_sessions
               WHERE user_id = ? AND ended_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (user_id,),
        ).fetchone()

        if not active:
            await reply("You aren't checked in right now. Check `/history` for your sessions.")
            return

        # The check-in time belongs to the first period of the shift.
        group_id = active["group_id"] or active["id"]
        first = conn.execute(
            """SELECT id, started_at, ended_at, people_count, rate_per_person_hour
               FROM work_sessions
               WHERE user_id = ? AND (id = ? OR group_id = ?)
               ORDER BY id LIMIT 1""",
            (user_id, group_id, group_id),
        ).fetchone()

        old = datetime.fromisoformat(first["started_at"])
        new = old.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)

        if new > now_local():
            await reply("The check-in time can't be in the future.")
            return

        if first["ended_at"] is None:
            conn.execute(
                "UPDATE work_sessions SET started_at = ? WHERE id = ?",
                (new.isoformat(), first["id"]),
            )
        else:
            ended = datetime.fromisoformat(first["ended_at"])
            if new >= ended:
                await reply(f"The check-in time must be before {ended:%H:%M}, when the people count changed.")
                return
            seconds = int((ended - new).total_seconds())
            earnings = calculate_earnings(
                seconds, first["people_count"] or 1,
                first["rate_per_person_hour"] or RATE_PER_HOUR,
            )
            conn.execute(
                """UPDATE work_sessions
                   SET started_at = ?, duration_seconds = ?, earnings = ?
                   WHERE id = ?""",
                (new.isoformat(), seconds, earnings, first["id"]),
            )

    await reply(f"✅ Check-in time changed from **{old:%H:%M}** to **{new:%H:%M} WIB**. You're still checked in.")


@bot.tree.command(name="status", description="Check whether you're currently working.")
async def status(interaction: discord.Interaction):
    if not await check_access(interaction):
        return

    with connect_db() as conn:
        active = conn.execute(
            """SELECT started_at, people_count, rate_per_person_hour FROM work_sessions
               WHERE user_id = ? AND ended_at IS NULL
               ORDER BY id DESC LIMIT 1""",
            (str(interaction.user.id),),
        ).fetchone()

    if not active:
        await interaction.response.send_message("⚪ You're currently **checked out**.")
        return

    started = datetime.fromisoformat(active["started_at"])
    elapsed = int((now_local() - started).total_seconds())
    await interaction.response.send_message(
        f"🟢 You're **checked in** since **{started:%H:%M WIB}**.\n"
        f"Elapsed time: **{format_duration(elapsed)}**\n"
        f"People: **{active['people_count'] or 1}**\n"
        f"Estimated earnings so far: **{money(calculate_earnings(elapsed, active['people_count'] or 1, active['rate_per_person_hour'] or RATE_PER_HOUR))}**"
    )


@bot.tree.command(name="today", description="See today's total hours and earnings.")
async def today(interaction: discord.Interaction):
    if not await check_access(interaction):
        return

    start_of_day = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = start_of_day + timedelta(days=1)

    with connect_db() as conn:
        rows = conn.execute(
            """SELECT started_at, ended_at, duration_seconds, earnings, people_count, rate_per_person_hour, id, group_id
               FROM work_sessions
               WHERE user_id = ? AND started_at >= ? AND started_at < ?
               ORDER BY started_at""",
            (str(interaction.user.id), start_of_day.isoformat(), end_of_day.isoformat()),
        ).fetchall()

    total_seconds = sum(
        row["duration_seconds"] or
        max(0, int((now_local() - datetime.fromisoformat(row["started_at"])).total_seconds()))
        for row in rows
    )
    total_earnings = sum(
        row["earnings"] if row["earnings"] is not None
        else calculate_earnings(
            max(0, int((now_local() - datetime.fromisoformat(row["started_at"])).total_seconds())),
            row["people_count"] or 1, row["rate_per_person_hour"] or RATE_PER_HOUR
        )
        for row in rows
    )

    await interaction.response.send_message(
        f"📅 **Today's summary ({start_of_day:%d %b %Y})**\n"
        f"Sessions: **{len({row['group_id'] or row['id'] for row in rows})}**\n"
        f"Total time: **{format_duration(total_seconds)}**\n"
        f"Total earnings: **{money(total_earnings)}**"
    )


@bot.tree.command(name="summary", description="See this month's total hours and earnings.")
async def summary(interaction: discord.Interaction):
    if not await check_access(interaction):
        return

    now = now_local()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    with connect_db() as conn:
        rows = conn.execute(
            """SELECT started_at, duration_seconds, earnings, people_count, rate_per_person_hour, id, group_id
               FROM work_sessions
               WHERE user_id = ? AND started_at >= ?
               ORDER BY started_at""",
            (str(interaction.user.id), month_start.isoformat()),
        ).fetchall()

    total_seconds = 0
    total_earnings = 0
    for row in rows:
        if row["duration_seconds"] is not None:
            total_seconds += row["duration_seconds"]
            total_earnings += row["earnings"] or 0
        else:
            elapsed = max(0, int((now - datetime.fromisoformat(row["started_at"])).total_seconds()))
            total_seconds += elapsed
            total_earnings += calculate_earnings(elapsed, row["people_count"] or 1, row["rate_per_person_hour"] or RATE_PER_HOUR)

    await interaction.response.send_message(
        f"📊 **Monthly summary ({now:%B %Y})**\n"
        f"Sessions: **{len({row['group_id'] or row['id'] for row in rows})}**\n"
        f"Total time: **{format_duration(total_seconds)}**\n"
        f"Total earnings: **{money(total_earnings)}**"
    )


@bot.tree.command(name="history", description="Show your 10 most recent work sessions.")
async def history(interaction: discord.Interaction):
    if not await check_access(interaction):
        return

    with connect_db() as conn:
        rows = conn.execute(
            """SELECT started_at, ended_at, duration_seconds, earnings, people_count, rate_per_person_hour
               FROM work_sessions WHERE user_id = ?
               ORDER BY id DESC LIMIT 10""",
            (str(interaction.user.id),),
        ).fetchall()

    if not rows:
        await interaction.response.send_message("No work sessions recorded yet.")
        return

    lines = []
    for row in rows:
        started = datetime.fromisoformat(row["started_at"])
        if row["ended_at"] is None:
            elapsed = max(0, int((now_local() - started).total_seconds()))
            lines.append(
                f"• {started:%d %b, %H:%M} — **IN PROGRESS** "
                f"({format_duration(elapsed)}, {row['people_count'] or 1} people, ~{money(calculate_earnings(elapsed, row['people_count'] or 1, row['rate_per_person_hour'] or RATE_PER_HOUR))})"
            )
        else:
            ended = datetime.fromisoformat(row["ended_at"])
            lines.append(
                f"• {started:%d %b, %H:%M}–{ended:%H:%M} — "
                f"{format_duration(row['duration_seconds'])}, {row['people_count'] or 1} people, {money(row['earnings'])}"
            )

    await interaction.response.send_message("🗂️ **Recent work sessions**\n" + "\n".join(lines))


if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN is missing. Add it to your .env file.")

bot.run(TOKEN)
