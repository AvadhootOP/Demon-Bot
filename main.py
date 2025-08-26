# main.py
# All-in-one Demon Hosting Discord Bot (Python, discord.py 2.x)
# Features:
# - Music (yt-dlp + FFmpeg): !join, !play, !pause, !resume, !skip, !stop, !queue, !leave
# - Ticket Panel (button) and close command
# - Welcome + auto-role on join
# - Invite tracking (basic)
# - Auto responder (add/remove/list responses)
# - Economy: chat coins, /balance, /daily, games reward coins
# - Shop & buy ranks (30 days expiry stored in DB; auto-remove after expiry)
# - Games: guess (number), rps (rock-paper-scissors), coinflip, tic-tac-toe (basic)
# - Purchase logger (SQLite) and admin restricted /log commands
#
# Requirements:
# pip install discord.py yt-dlp PyNaCl
# FFmpeg must be installed and in PATH for music to work.
# Put your token in the environment variable DISCORD_TOKEN or replace it below.
#
# Run: python main.py

import os
import sqlite3
import asyncio
import random
import datetime
import traceback
from typing import Optional, List, Dict

import discord
from discord.ext import commands, tasks

# Try to enable keep_alive if you have keep_alive.py (optional)
try:
    from keep_alive import keep_alive
    KEEP_ALIVE_AVAILABLE = True
except Exception:
    KEEP_ALIVE_AVAILABLE = False

# For music
import yt_dlp  # pip install yt-dlp

# ---------------------------
# Config
# ---------------------------
BOT_PREFIX = "!"
DB_FILE = "demon_hosting.db"
COINS_PER_MESSAGE = 1  # coins earned per message
DAILY_REWARD = 200

# ---------------------------
# Intents & Bot
# ---------------------------
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True
bot = commands.Bot(command_prefix=BOT_PREFIX, intents=intents)

# ---------------------------
# Database Setup (SQLite)
# ---------------------------
def db_connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    con = db_connect()
    cur = con.cursor()
    # settings: per guild
    cur.execute("""
    CREATE TABLE IF NOT EXISTS settings(
        guild_id INTEGER PRIMARY KEY,
        welcome_channel INTEGER,
        logs_channel INTEGER,
        autorole_id INTEGER,
        ticket_category INTEGER,
        max_tickets_per_user INTEGER DEFAULT 3
    )""")
    # economy
    cur.execute("""
    CREATE TABLE IF NOT EXISTS economy(
        user_id INTEGER PRIMARY KEY,
        coins INTEGER DEFAULT 0,
        last_daily TEXT
    )""")
    # shop (role_name stored as text, role_id optional)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS shop(
        role_id INTEGER PRIMARY KEY,
        role_name TEXT,
        price INTEGER,
        duration_days INTEGER DEFAULT 30
    )""")
    # purchases (for expiration)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS purchases(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        role_id INTEGER,
        bought_at TEXT,
        expires_at TEXT
    )""")
    # customers / purchase logs
    cur.execute("""
    CREATE TABLE IF NOT EXISTS purchase_logs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER,
        buyer_id INTEGER,
        buyer_tag TEXT,
        plan_name TEXT,
        purchase_date TEXT,
        renew_date TEXT,
        amount REAL,
        notes TEXT
    )""")
    # autoresponder triggers
    cur.execute("""
    CREATE TABLE IF NOT EXISTS autoresponse(
        trigger TEXT PRIMARY KEY,
        response TEXT
    )""")
    # invites tracking
    cur.execute("""
    CREATE TABLE IF NOT EXISTS invites(
        guild_id INTEGER,
        inviter_id INTEGER,
        invite_code TEXT,
        uses INTEGER,
        PRIMARY KEY (guild_id, invite_code)
    )""")
    con.commit()
    con.close()

init_db()

# ---------------------------
# Helpers: economy & shop
# ---------------------------
def get_coins(user_id: int) -> int:
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT coins FROM economy WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    con.close()
    return row["coins"] if row else 0

def add_coins(user_id: int, amount: int):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR IGNORE INTO economy(user_id, coins) VALUES (?,?)", (user_id, 0))
    cur.execute("UPDATE economy SET coins = coins + ? WHERE user_id=?", (amount, user_id))
    con.commit(); con.close()

def set_coins(user_id: int, amount: int):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO economy(user_id, coins) VALUES (?,?)", (user_id, amount))
    con.commit(); con.close()

def can_claim_daily(user_id: int) -> bool:
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT last_daily FROM economy WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    con.close()
    if not row or not row["last_daily"]:
        return True
    last = datetime.datetime.fromisoformat(row["last_daily"])
    return (datetime.datetime.utcnow() - last).total_seconds() >= 86400

def set_daily_claim(user_id: int):
    con = db_connect(); cur = con.cursor()
    now = datetime.datetime.utcnow().isoformat()
    cur.execute("INSERT OR IGNORE INTO economy(user_id, coins, last_daily) VALUES (?,?,?)", (user_id, 0, now))
    cur.execute("UPDATE economy SET last_daily=? WHERE user_id=?", (now, user_id))
    con.commit(); con.close()

def add_shop_item(role: discord.Role, price: int, duration_days: int = 30):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO shop(role_id, role_name, price, duration_days) VALUES (?,?,?,?)",
                (role.id, role.name, price, duration_days))
    con.commit(); con.close()

def remove_shop_item(role: discord.Role):
    con = db_connect(); cur = con.cursor()
    cur.execute("DELETE FROM shop WHERE role_id=?", (role.id,))
    con.commit(); con.close()

def get_shop_items() -> List[sqlite3.Row]:
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT role_id, role_name, price, duration_days FROM shop")
    rows = cur.fetchall(); con.close()
    return rows

def record_purchase(user_id: int, role_id: int, duration_days: int):
    con = db_connect(); cur = con.cursor()
    now = datetime.datetime.utcnow()
    expires = now + datetime.timedelta(days=duration_days)
    cur.execute("INSERT INTO purchases(user_id, role_id, bought_at, expires_at) VALUES (?,?,?,?)",
                (user_id, role_id, now.isoformat(), expires.isoformat()))
    con.commit(); con.close()

def get_active_purchases(user_id: int) -> List[sqlite3.Row]:
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT id, role_id, bought_at, expires_at FROM purchases WHERE user_id=?", (user_id,))
    rows = cur.fetchall(); con.close()
    return rows

def remove_expired_purchases():
    con = db_connect(); cur = con.cursor()
    now = datetime.datetime.utcnow().isoformat()
    cur.execute("DELETE FROM purchases WHERE expires_at <= ?", (now,))
    con.commit(); con.close()

# ---------------------------
# Purchase Logger (admin)
# ---------------------------
def insert_purchase_log(guild_id:int, buyer: discord.Member, plan_name: str, purchase_date: str, renew_date: str, amount: float, notes: str = ""):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT INTO purchase_logs(guild_id, buyer_id, buyer_tag, plan_name, purchase_date, renew_date, amount, notes) VALUES (?,?,?,?,?,?,?,?)",
                (guild_id, buyer.id, str(buyer), plan_name, purchase_date, renew_date, amount, notes))
    con.commit(); con.close()

def fetch_logs_for_user(guild_id:int, user_id:int):
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT id, plan_name, purchase_date, renew_date, amount, notes FROM purchase_logs WHERE guild_id=? AND buyer_id=? ORDER BY renew_date ASC", (guild_id, user_id))
    rows = cur.fetchall(); con.close()
    return rows

# ---------------------------
# Autoresponder
# ---------------------------
def add_autoresponse(trigger: str, response: str):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO autoresponse(trigger, response) VALUES (?,?)", (trigger.lower(), response))
    con.commit(); con.close()

def remove_autoresponse(trigger: str):
    con = db_connect(); cur = con.cursor()
    cur.execute("DELETE FROM autoresponse WHERE trigger=?", (trigger.lower(),))
    con.commit(); con.close()

def list_autoresponses():
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT trigger, response FROM autoresponse")
    rows = cur.fetchall(); con.close()
    return rows

# ---------------------------
# Invite tracking helpers
# ---------------------------
async def cache_guild_invites(guild: discord.Guild):
    con = db_connect(); cur = con.cursor()
    try:
        invites = await guild.invites()
    except Exception:
        invites = []
    for inv in invites:
        cur.execute("INSERT OR REPLACE INTO invites(guild_id, inviter_id, invite_code, uses) VALUES (?,?,?,?)",
                    (guild.id, inv.inviter.id if inv.inviter else None, inv.code, inv.uses))
    con.commit(); con.close()

# ---------------------------
# Music (yt-dlp + FFmpeg)
# ---------------------------
YTDL_OPTS = {
    'format': 'bestaudio/best',
    'noplaylist': True,
    'quiet': True,
    'no_warnings': True,
    'default_search': 'auto',
}

FFMPEG_OPTIONS = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
    'options': '-vn'
}

ytdl = yt_dlp.YoutubeDL(YTDL_OPTS)

class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, volume=0.5):
        super().__init__(source, volume)
        self.data = data
        self.title = data.get('title')
        self.url = data.get('url')

    @classmethod
    async def from_url(cls, url: str, *, loop=None):
        loop = loop or asyncio.get_event_loop()
        data = await loop.run_in_executor(None, lambda: ytdl.extract_info(url, download=False))
        if 'entries' in data:
            data = data['entries'][0]
        # get direct url for ffmpeg
        webpage_url = data.get('url')
        # create FFmpegPCMAudio with the extract url
        return {'webpage_url': data.get('webpage_url', url), 'title': data.get('title'), 'url': data.get('url')}

# Per-guild music queue state
class GuildMusicState:
    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()
        self.current: Optional[discord.FFmpegPCMAudio] = None
        self.playing = False

music_states: Dict[int, GuildMusicState] = {}

def get_music_state(guild_id: int) -> GuildMusicState:
    if guild_id not in music_states:
        music_states[guild_id] = GuildMusicState()
    return music_states[guild_id]

async def audio_player_task(guild: discord.Guild, voice_client: discord.VoiceClient):
    state = get_music_state(guild.id)
    while True:
        try:
            source_entry = await state.queue.get()
            if source_entry is None:  # sentinel to stop
                break
            url = source_entry['url']
            # play using FFmpegPCMAudio with the url
            voice_client.play(discord.FFmpegPCMAudio(url, **FFMPEG_OPTIONS), after=lambda e: print('Player error: %s' % e) if e else None)
            await asyncio.sleep(1)
            # wait until finished
            while voice_client.is_playing() or voice_client.is_paused():
                await asyncio.sleep(1)
        except Exception as e:
            print("Error in audio_player_task:", e)
            traceback.print_exc()
            await asyncio.sleep(1)
    state.playing = False

# ---------------------------
# Tasks: expiry check
# ---------------------------
@tasks.loop(minutes=60)
async def expiry_task():
    # Remove expired roles and purchases
    try:
        con = db_connect(); cur = con.cursor()
        now = datetime.datetime.utcnow().isoformat()
        cur.execute("SELECT id, user_id, role_id, expires_at FROM purchases WHERE expires_at <= ?", (now,))
        rows = cur.fetchall()
        for r in rows:
            user_id = r["user_id"]
            role_id = r["role_id"]
            # remove role from every guild that has that role and that member
            for guild in bot.guilds:
                role = guild.get_role(role_id)
                if role:
                    member = guild.get_member(user_id)
                    if member:
                        try:
                            await member.remove_roles(role)
                            # send DM
                            try:
                                await member.send(f"Your role **{role.name}** has expired and was removed.")
                            except:
                                pass
                        except:
                            pass
        # clear expired purchases from DB
        cur.execute("DELETE FROM purchases WHERE expires_at <= ?", (now,))
        con.commit(); con.close()
    except Exception as e:
        print("Expiry task error:", e)
        traceback.print_exc()

@expiry_task.before_loop
async def before_expiry():
    await bot.wait_until_ready()

# ---------------------------
# Events
# ---------------------------
@bot.event
async def on_ready():
    print(f"? Logged in as {bot.user} (ID: {bot.user.id})")
    # cache invites for all guilds
    for guild in bot.guilds:
        await cache_guild_invites(guild)
    expiry_task.start()

@bot.event
async def on_guild_join(guild):
    # When added to new guild, cache invites
    await cache_guild_invites(guild)

@bot.event
async def on_invite_create(invite):
    # update DB
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO invites(guild_id, inviter_id, invite_code, uses) VALUES (?,?,?,?)",
                (invite.guild.id, invite.inviter.id if invite.inviter else None, invite.code, invite.uses))
    con.commit(); con.close()

@bot.event
async def on_member_join(member):
    # welcome message & autorole
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT welcome_channel, autorole_id FROM settings WHERE guild_id=?", (member.guild.id,))
    row = cur.fetchone()
    if row:
        if row["welcome_channel"]:
            ch = member.guild.get_channel(row["welcome_channel"])
            if ch:
                try:
                    await ch.send(f"?? Welcome {member.mention} to **{member.guild.name}**!")
                except:
                    pass
        if row["autorole_id"]:
            role = member.guild.get_role(row["autorole_id"])
            if role:
                try:
                    await member.add_roles(role)
                except:
                    pass
    # simple invite tracking: check which invite increased
    try:
        invites_before = {}
        con = db_connect(); cur = con.cursor()
        cur.execute("SELECT invite_code, uses FROM invites WHERE guild_id=?", (member.guild.id,))
        for r in cur.fetchall():
            invites_before[r["invite_code"]] = r["uses"]
        # fetch current invites
        invites_now = await member.guild.invites()
        for inv in invites_now:
            old_uses = invites_before.get(inv.code, 0)
            if inv.uses > old_uses:
                # this invite used
                inviter = inv.inviter
                # store/update
                cur.execute("INSERT OR REPLACE INTO invites(guild_id, inviter_id, invite_code, uses) VALUES (?,?,?,?)",
                            (member.guild.id, inviter.id if inviter else None, inv.code, inv.uses))
                con.commit()
                # optionally DM inviter
                try:
                    if inviter:
                        await inviter.send(f"?? {member.display_name} joined using your invite to {member.guild.name}!")
                except:
                    pass
                break
        con.close()
    except Exception:
        pass

# ---------------------------
# Commands: Settings & Logger
# ---------------------------
@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def setwelcome(ctx, channel: discord.TextChannel):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO settings(guild_id, welcome_channel) VALUES (?, COALESCE((SELECT welcome_channel FROM settings WHERE guild_id=?), ?))", (ctx.guild.id, ctx.guild.id, channel.id))
    con.commit(); con.close()
    await ctx.send(f"? Welcome channel set to {channel.mention}")

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def setautorole(ctx, role: discord.Role):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO settings(guild_id, autorole_id) VALUES (?, COALESCE((SELECT autorole_id FROM settings WHERE guild_id=?), ?))", (ctx.guild.id, ctx.guild.id, role.id))
    con.commit(); con.close()
    await ctx.send(f"? Autorole set to {role.name}")

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def setlogs(ctx, channel: discord.TextChannel):
    con = db_connect(); cur = con.cursor()
    cur.execute("INSERT OR REPLACE INTO settings(guild_id, logs_channel) VALUES (?, COALESCE((SELECT logs_channel FROM settings WHERE guild_id=?), ?))", (ctx.guild.id, ctx.guild.id, channel.id))
    con.commit(); con.close()
    await ctx.send(f"? Logs channel set to {channel.mention}")

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def logadd(ctx, member: discord.Member, plan: str, renew: str, amount: float):
    # admin use: record purchase log and optionally post to logs channel
    insert_purchase_log(ctx.guild.id, member, plan, datetime.datetime.utcnow().date().isoformat(), renew, amount)
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT logs_channel FROM settings WHERE guild_id=?", (ctx.guild.id,))
    row = cur.fetchone(); con.close()
    if row and row["logs_channel"]:
        ch = ctx.guild.get_channel(row["logs_channel"])
        if ch:
            await ch.send(f"?? Purchase logged: {member.mention}  {plan}  renew {renew}  {amount}")
    await ctx.send(f"? Logged purchase for {member.mention}")

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def logshow(ctx, user: discord.Member):
    rows = fetch_logs_for_user(ctx.guild.id, user.id)
    if not rows:
        return await ctx.send("No logs for this user.")
    lines = []
    for r in rows:
        lines.append(f"#{r['id']}  {r['plan_name']}  renew {r['renew_date']}  ?{r['amount']}")
    # split if long
    for chunk_start in range(0, len(lines), 10):
        await ctx.send("\n".join(lines[chunk_start:chunk_start+10]))

# ---------------------------
# Commands: Auto-responder
# ---------------------------
@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def addresponse(ctx, trigger: str, *, response: str):
    add_autoresponse(trigger, response)
    await ctx.send(f"? Added autoresponse for `{trigger}`")

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def removeresponse(ctx, trigger: str):
    remove_autoresponse(trigger)
    await ctx.send(f"? Removed autoresponse for `{trigger}`")

@bot.command()
async def listresponses(ctx):
    rows = list_autoresponses()
    if not rows:
        return await ctx.send("No autoresponses set.")
    await ctx.send("\n".join([f"`{r['trigger']}` ? {r['response']}" for r in rows]))

# ---------------------------
# Commands: Economy & Shop
# ---------------------------
@bot.command()
async def balance(ctx, member: Optional[discord.Member]=None):
    target = member or ctx.author
    bal = get_coins(target.id)
    await ctx.send(f"?? {target.mention} has **{bal} coins**")

@bot.command()
async def daily(ctx):
    u = ctx.author.id
    if can_claim_daily(u):
        add_coins(u, DAILY_REWARD)
        set_daily_claim(u)
        await ctx.send(f"? You claimed your daily **{DAILY_REWARD} coins**!")
    else:
        await ctx.send("? You already claimed daily. Come back later.")

@bot.command()
@commands.has_guild_permissions(administrator=True)
async def shopadd(ctx, role: discord.Role, price: int, days: int = 30):
    add_shop_item(role, price, days)
    await ctx.send(f"? Added **{role.name}** to shop for {price} coins ({days} days)")

@bot.command()
@commands.has_guild_permissions(administrator=True)
async def shopremove(ctx, role: discord.Role):
    remove_shop_item(role)
    await ctx.send(f"? Removed {role.name} from shop")

@bot.command()
async def shop(ctx):
    items = get_shop_items()
    if not items:
        return await ctx.send("?? Shop is empty.")
    lines = []
    for r in items:
        lines.append(f"<@&{r['role_id']}>  {r['role_name']}  {r['price']} coins  {r['duration_days']} days")
    await ctx.send("??? **Shop:**\n" + "\n".join(lines))

@bot.command()
async def buy(ctx, role: discord.Role):
    # buy a role from shop
    con = db_connect(); cur = con.cursor()
    cur.execute("SELECT price, duration_days FROM shop WHERE role_id=?", (role.id,))
    row = cur.fetchone(); con.close()
    if not row:
        return await ctx.send("? That role is not in the shop.")
    price = row["price"]; days = row["duration_days"]
    if get_coins(ctx.author.id) < price:
        return await ctx.send("? Not enough coins.")
    # deduct and assign role
    add_coins(ctx.author.id, -price)
    try:
        await ctx.author.add_roles(role)
    except Exception as e:
        return await ctx.send("?? Could not assign role (check bot permissions).")
    record_purchase(ctx.author.id, role.id, days)
    await ctx.send(f"? You bought **{role.name}** for {price} coins. Role lasts {days} days.")

# ---------------------------
# Commands: Games
# ---------------------------
@bot.command()
async def rps(ctx, choice: str):
    choice = choice.lower()
    options = ["rock", "paper", "scissors"]
    if choice not in options:
        return await ctx.send("Choose rock, paper, or scissors.")
    bot_choice = random.choice(options)
    if choice == bot_choice:
        result = "It's a tie!"
    elif (choice == "rock" and bot_choice == "scissors") or (choice == "paper" and bot_choice == "rock") or (choice == "scissors" and bot_choice == "paper"):
        result = "You win! (+20 coins)"
        add_coins(ctx.author.id, 20)
    else:
        result = "You lose. (no coins)"
    await ctx.send(f"You: **{choice}** | Bot: **{bot_choice}** ? {result}")

@bot.command()
async def coinflip(ctx, guess: Optional[str]=None):
    result = random.choice(["heads", "tails"])
    if not guess:
        return await ctx.send(f"?? It's **{result}**")
    if guess.lower() == result:
        add_coins(ctx.author.id, 10)
        await ctx.send(f"?? You guessed **{guess}**  it's **{result}**. You win 10 coins!")
    else:
        await ctx.send(f"?? You guessed **{guess}**  it's **{result}**. You lose.")

@bot.command()
async def guessnum(ctx, number: int):
    answer = random.randint(1, 20)
    if number == answer:
        add_coins(ctx.author.id, 100)
        await ctx.send(f"?? Correct! You guessed {answer}. +100 coins.")
    else:
        await ctx.send(f"? Wrong. It was {answer}.")

# Simple Tic-Tac-Toe (two players, minimal)
# This implementation is minimal: start with !tictactoe @opponent
ongoing_ttt = {}  # channel_id -> game state

def ttt_new_board():
    return [" "] * 9

def ttt_display(board):
    return (f"{board[0]}|{board[1]}|{board[2]}\n"
            f"-+-+-\n"
            f"{board[3]}|{board[4]}|{board[5]}\n"
            f"-+-+-\n"
            f"{board[6]}|{board[7]}|{board[8]}")

def ttt_check_win(board, sym):
    wins = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    return any(board[a]==board[b]==board[c]==sym for a,b,c in wins)

@bot.command()
async def tictactoe(ctx, opponent: discord.Member):
    if ctx.channel.id in ongoing_ttt:
        return await ctx.send("A tictactoe game is already running in this channel.")
    board = ttt_new_board()
    state = {
        "players": [ctx.author.id, opponent.id],
        "symbols": {ctx.author.id: "X", opponent.id: "O"},
        "board": board,
        "turn": ctx.author.id
    }
    ongoing_ttt[ctx.channel.id] = state
    await ctx.send(f"TicTacToe started: {ctx.author.mention} (X) vs {opponent.mention} (O)\n{ttt_display(board)}\nMake a move with `!move <1-9>` (1=top-left)")

@bot.command()
async def move(ctx, pos: int):
    state = ongoing_ttt.get(ctx.channel.id)
    if not state:
        return await ctx.send("No active tictactoe game here.")
    if ctx.author.id != state["turn"]:
        return await ctx.send("It's not your turn.")
    if pos < 1 or pos > 9:
        return await ctx.send("Choose position 1-9.")
    board = state["board"]
    idx = pos - 1
    if board[idx] != " ":
        return await ctx.send("That cell is taken.")
    board[idx] = state["symbols"][ctx.author.id]
    # check win
    if ttt_check_win(board, state["symbols"][ctx.author.id]):
        await ctx.send(f"{ctx.author.mention} wins!\n{ttt_display(board)}")
        add_coins(ctx.author.id, 50)
        del ongoing_ttt[ctx.channel.id]
        return
    # check draw
    if " " not in board:
        await ctx.send(f"Draw!\n{ttt_display(board)}")
        del ongoing_ttt[ctx.channel.id]
        return
    # switch turn
    state["turn"] = state["players"][0] if state["turn"] == state["players"][1] else state["players"][1]
    await ctx.send(f"{ttt_display(board)}\nNext: <@{state['turn']}>")

# ---------------------------
# Ticket Panel (Button)
# ---------------------------
class TicketView(discord.ui.View):
    def __init__(self, support_role_id: Optional[int] = None):
        super().__init__(timeout=None)
        self.support_role_id = support_role_id

    @discord.ui.button(label="Open Ticket", style=discord.ButtonStyle.green, emoji="??", custom_id="open_ticket_button")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        user = interaction.user
        # find ticket category if configured
        con = db_connect(); cur = con.cursor()
        cur.execute("SELECT ticket_category FROM settings WHERE guild_id=?", (guild.id,))
        row = cur.fetchone(); con.close()
        category = None
        if row and row["ticket_category"]:
            category = guild.get_channel(row["ticket_category"])
        # create channel
        name = f"ticket-{user.name.lower()}"
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
            guild.me: discord.PermissionOverwrite(read_messages=True)
        }
        if self.support_role_id:
            role = guild.get_role(self.support_role_id)
            if role:
                overwrites[role] = discord.PermissionOverwrite(read_messages=True, send_messages=True)
        ch = await guild.create_text_channel(name, overwrites=overwrites, category=category)
        # ticket message with close button
        close_view = discord.ui.View()
        async def close_callback(inter: discord.Interaction):
            if inter.user == user or inter.user.guild_permissions.manage_guild:
                await inter.response.send_message("Closing ticket in 5 seconds...", ephemeral=True)
                await asyncio.sleep(5)
                try:
                    await ch.delete()
                except:
                    pass
            else:
                await inter.response.send_message("You cannot close this ticket.", ephemeral=True)
        btn = discord.ui.Button(label="Close Ticket", style=discord.ButtonStyle.red)
        btn.callback = close_callback
        close_view.add_item(btn)
        await ch.send(f"Ticket opened by {user.mention}. Support will be with you soon.", view=close_view)
        await interaction.response.send_message(f"? Ticket created: {ch.mention}", ephemeral=True)

@bot.command()
@commands.has_guild_permissions(manage_guild=True)
async def ticketpanel(ctx, support_role: Optional[discord.Role]=None):
    view = TicketView(support_role.id if support_role else None)
    await ctx.send("?? Click to open a support ticket:", view=view)
    await ctx.send("? Ticket panel posted.")

# ---------------------------
# Music Commands
# ---------------------------
@bot.command()
async def join(ctx):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.send("You must be in a voice channel.")
    channel = ctx.author.voice.channel
    vc = ctx.guild.voice_client
    if vc and vc.channel.id == channel.id:
        return await ctx.send("Already connected.")
    try:
        await channel.connect()
        await ctx.send(f"Connected to **{channel.name}**")
    except Exception as e:
        await ctx.send("Could not join voice channel.")
        print(e)

@bot.command()
async def leave(ctx):
    vc = ctx.guild.voice_client
    if not vc:
        return await ctx.send("Not connected.")
    await vc.disconnect()
    await ctx.send("Disconnected.")

@bot.command()
async def play(ctx, *, query: str):
    # search & enqueue
    vc = ctx.guild.voice_client
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.send("Join a voice channel first.")
    if not vc:
        await ctx.author.voice.channel.connect()
        vc = ctx.guild.voice_client
    try:
        loop = asyncio.get_event_loop()
        info = await loop.run_in_executor(None, lambda: ytdl.extract_info(query, download=False))
        if 'entries' in info:
            info = info['entries'][0]
        url = info['url']  # direct streamable url
        title = info.get('title', query)
        state = get_music_state(ctx.guild.id)
        await state.queue.put({'url': url, 'title': title})
        await ctx.send(f"? Queued **{title}**")
        if not state.playing:
            state.playing = True
            bot.loop.create_task(audio_player_task(ctx.guild, vc))
    except Exception as e:
        await ctx.send("Error playing track.")
        print("play error:", e)
        traceback.print_exc()

@bot.command()
async def pause(ctx):
    vc = ctx.guild.voice_client
    if not vc or not vc.is_playing():
        return await ctx.send("Nothing is playing.")
    vc.pause()
    await ctx.send("? Paused.")

@bot.command()
async def resume(ctx):
    vc = ctx.guild.voice_client
    if not vc or not vc.is_paused():
        return await ctx.send("Not paused.")
    vc.resume()
    await ctx.send("? Resumed.")

@bot.command()
async def skip(ctx):
    vc = ctx.guild.voice_client
    state = get_music_state(ctx.guild.id)
    if not vc or not vc.is_playing():
        return await ctx.send("Nothing is playing.")
    vc.stop()
    await ctx.send("? Skipped.")

@bot.command()
async def queue(ctx):
    state = get_music_state(ctx.guild.id)
    items = list(state.queue._queue)
    if not items:
        return await ctx.send("Queue is empty.")
    lines = [f"{i+1}. {it.get('title','(unknown)')}" for i, it in enumerate(items)]
    await ctx.send("**Queue:**\n" + "\n".join(lines))

# ---------------------------
# Error handling
# ---------------------------
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("? You don't have permission to run this command.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("? Missing required argument.")
    else:
        await ctx.send("?? Error: " + str(error))
        traceback.print_exc()

# ---------------------------
# Start
# ---------------------------
def main():
    if KEEP_ALIVE_AVAILABLE:
        try:
            keep_alive()
            print("keep_alive started.")
        except Exception:
            pass
    TOKEN = os.getenv("MTQwNzM1Mzk5OTE0MDg1MTc1Mg.G5clVf.rifW_eAt-aBpV5hgV7oFzcF3NjvYWBOJBkiavc") or ""
    if not TOKEN:
        print("Error: Set DISCORD_TOKEN environment variable.")
        return
    bot.run(TOKEN)

if __name__ == "__main__":
    main()

