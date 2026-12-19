import discord
from discord.ext import commands, tasks
import asyncio
import subprocess
import json
from datetime import datetime, timedelta
import shlex
import logging
import shutil
import os
from typing import Optional, List, Dict, Any
import threading
import time
import sqlite3
import random
import requests
import secrets
import string
import re
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv('DISCORD_TOKEN', '').strip()
BOT_NAME = os.getenv('BOT_NAME', 'NovaNodes Vps Manager')
PREFIX = os.getenv('PREFIX', '!')
YOUR_SERVER_IP = os.getenv('YOUR_SERVER_IP', '127.0.0.1')
BRAND_ICON_URL = os.getenv('BRAND_ICON_URL', 'https://cdn.discordapp.com/attachments/1582313383812661351/1583767032321671178/NovaNodes_Non_Animated.webp?ex=6b27957d&is=6b2643fd&hm=d5381e30fd044d6d82481c893c3010160659f84261b69fd14c55536cd771bf0e')
GITHUB_USER = os.getenv('GITHUB_USER', '').strip()
GITHUB_REPO = os.getenv('GITHUB_REPO', '').strip()
GITHUB_URL = f"https://github.com/{GITHUB_USER}/{GITHUB_REPO}" if GITHUB_USER and GITHUB_REPO else ""

_cached_public_ip = None

def get_public_ip() -> str:
    global _cached_public_ip
    if _cached_public_ip:
        return _cached_public_ip
    try:
        resp = requests.get("https://ifconfig.me/ip", timeout=5)
        ip = resp.text.strip()
        if ip:
            _cached_public_ip = ip
            return ip
    except Exception as e:
        logger.warning(f"Failed to fetch public IP: {e}")
    return YOUR_SERVER_IP

_raw_main_admin_ids = os.getenv('MAIN_ADMIN_ID', '1422824826963492957')
MAIN_ADMIN_IDS_ENV = [uid.strip() for uid in _raw_main_admin_ids.split(',') if uid.strip()]
MAIN_ADMIN_ID = int(MAIN_ADMIN_IDS_ENV[0])
VPS_USER_ROLE_ID = int(os.getenv('VPS_USER_ROLE_ID', '1422824826963492957'))
DEFAULT_STORAGE_POOL = os.getenv('DEFAULT_STORAGE_POOL', 'default')
BOT_VERSION = os.getenv('BOT_VERSION', '9.0-PRO')
BOT_DEVELOPER = os.getenv('BOT_DEVELOPER', 'GUTSS_FF [OFFICIAL]')

OS_OPTIONS = [
    {"label": "Ubuntu 20.04 LTS", "value": "ubuntu:20.04"},
    {"label": "Ubuntu 22.04 LTS", "value": "ubuntu:22.04"},
    {"label": "Ubuntu 24.04 LTS", "value": "ubuntu:24.04"},
    {"label": "Debian 10 (Buster)", "value": "images:debian/10"},
    {"label": "Debian 11 (Bullseye)", "value": "images:debian/11"},
    {"label": "Debian 12 (Bookworm)", "value": "images:debian/12"},
    {"label": "Debian 13 (Trixie)", "value": "images:debian/13"},
]

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.FileHandler('bot.log'), logging.StreamHandler()]
)
logger = logging.getLogger(f'{BOT_NAME.lower().replace(" ", "_")}_vps_bot')

def get_db():
    conn = sqlite3.connect('vps.db')
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''CREATE TABLE IF NOT EXISTS admins (user_id TEXT PRIMARY KEY)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS main_admins (user_id TEXT PRIMARY KEY)''')
    for uid in MAIN_ADMIN_IDS_ENV:
        cur.execute('INSERT OR IGNORE INTO main_admins (user_id) VALUES (?)', (uid,))
    cur.execute('''CREATE TABLE IF NOT EXISTS nodes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        location TEXT,
        total_vps INTEGER,
        tags TEXT DEFAULT '[]',
        api_key TEXT,
        url TEXT,
        is_local INTEGER DEFAULT 0
    )''')
    cur.execute('SELECT COUNT(*) FROM nodes WHERE is_local = 1')
    if cur.fetchone()[0] == 0:
        cur.execute('INSERT INTO nodes (name, location, total_vps, tags, api_key, url, is_local) VALUES (?, ?, ?, ?, ?, ?, ?)',
                    ('Local Node', 'Local', 100, '[]', None, None, 1))
    cur.execute('''CREATE TABLE IF NOT EXISTS vps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        node_id INTEGER NOT NULL DEFAULT 1,
        container_name TEXT UNIQUE NOT NULL,
        ram TEXT NOT NULL,
        cpu TEXT NOT NULL,
        storage TEXT NOT NULL,
        config TEXT NOT NULL,
        os_version TEXT DEFAULT 'ubuntu:22.04',
        status TEXT DEFAULT 'stopped',
        suspended INTEGER DEFAULT 0,
        whitelisted INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        shared_with TEXT DEFAULT '[]',
        suspension_history TEXT DEFAULT '[]',
        root_password TEXT DEFAULT ''
    )''')
    cur.execute('PRAGMA table_info(vps)')
    columns = [col[1] for col in cur.fetchall()]
    if 'os_version' not in columns:
        cur.execute("ALTER TABLE vps ADD COLUMN os_version TEXT DEFAULT 'ubuntu:22.04'")
    if 'node_id' not in columns:
        cur.execute("ALTER TABLE vps ADD COLUMN node_id INTEGER DEFAULT 1")
    if 'root_password' not in columns:
        cur.execute("ALTER TABLE vps ADD COLUMN root_password TEXT DEFAULT ''")
    cur.execute('''CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)''')
    for key, value in [('cpu_threshold', '90'), ('ram_threshold', '90'), ('prefix', PREFIX)]:
        cur.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', (key, value))
    cur.execute('''CREATE TABLE IF NOT EXISTS port_allocations (user_id TEXT PRIMARY KEY, allocated_ports INTEGER DEFAULT 0)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS port_forwards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        vps_container TEXT NOT NULL,
        vps_port INTEGER NOT NULL,
        host_port INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )''')
    cur.execute('''CREATE TABLE IF NOT EXISTS vps_activity (
        container_name TEXT PRIMARY KEY,
        last_active TEXT NOT NULL,
        window_start TEXT NOT NULL,
        window_cpu REAL DEFAULT 0,
        last_cpu REAL DEFAULT 0,
        last_sample TEXT
    )''')
    cur.execute('''CREATE TABLE IF NOT EXISTS inactivity_notices (
        user_id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        deadline TEXT NOT NULL,
        delete_at TEXT,
        containers TEXT DEFAULT '[]',
        channel_id TEXT,
        message_id TEXT
    )''')
    conn.commit()
    conn.close()

def get_setting(key: str, default: Any = None):
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT value FROM settings WHERE key = ?', (key,))
    row = cur.fetchone(); conn.close()
    return row[0] if row else default

def set_setting(key: str, value: str):
    conn = get_db(); cur = conn.cursor()
    cur.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, value))
    conn.commit(); conn.close()

def get_nodes() -> List[Dict]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM nodes')
    nodes = [dict(r) for r in cur.fetchall()]; conn.close()
    for n in nodes:
        n['tags'] = json.loads(n['tags'])
    return nodes

def get_node(node_id: int) -> Optional[Dict]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM nodes WHERE id = ?', (node_id,))
    row = cur.fetchone(); conn.close()
    if row:
        node = dict(row); node['tags'] = json.loads(node['tags']); return node
    return None

def get_current_vps_count(node_id: int) -> int:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT COUNT(*) FROM vps WHERE node_id = ?', (node_id,))
    count = cur.fetchone()[0]; conn.close(); return count

def get_vps_data() -> Dict[str, List[Dict[str, Any]]]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM vps')
    rows = cur.fetchall(); conn.close()
    data = {}
    for row in rows:
        uid = row['user_id']
        data.setdefault(uid, [])
        v = dict(row)
        v['shared_with'] = json.loads(v['shared_with'])
        v['suspension_history'] = json.loads(v['suspension_history'])
        v['suspended'] = bool(v['suspended'])
        v['whitelisted'] = bool(v['whitelisted'])
        v['os_version'] = v.get('os_version', 'ubuntu:22.04')
        data[uid].append(v)
    return data

def get_admins() -> List[str]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT user_id FROM admins')
    rows = cur.fetchall(); conn.close()
    return [r['user_id'] for r in rows]

def get_main_admins() -> List[str]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT user_id FROM main_admins')
    rows = cur.fetchall(); conn.close()
    ids = [r['user_id'] for r in rows]
    return ids if ids else [str(MAIN_ADMIN_ID)]

def save_main_admins():
    conn = get_db(); cur = conn.cursor()
    cur.execute('DELETE FROM main_admins')
    for uid in main_admin_ids:
        cur.execute('INSERT INTO main_admins (user_id) VALUES (?)', (uid,))
    conn.commit(); conn.close()

def save_vps_data():
    conn = get_db(); cur = conn.cursor()
    for uid, vps_list in vps_data.items():
        for v in vps_list:
            shared_json = json.dumps(v['shared_with'])
            history_json = json.dumps(v['suspension_history'])
            suspended_int = 1 if v['suspended'] else 0
            whitelisted_int = 1 if v.get('whitelisted', False) else 0
            os_ver = v.get('os_version', 'ubuntu:22.04')
            created_at = v.get('created_at', datetime.now().isoformat())
            node_id = v.get('node_id', 1)
            root_password = v.get('root_password', '')
            if 'id' not in v or v['id'] is None:
                cur.execute('''INSERT INTO vps (user_id, node_id, container_name, ram, cpu, storage, config, os_version, status, suspended, whitelisted, created_at, shared_with, suspension_history, root_password)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                            (uid, node_id, v['container_name'], v['ram'], v['cpu'], v['storage'], v['config'],
                             os_ver, v['status'], suspended_int, whitelisted_int,
                             created_at, shared_json, history_json, root_password))
                v['id'] = cur.lastrowid
            else:
                cur.execute('''UPDATE vps SET user_id = ?, node_id = ?, container_name = ?, ram = ?, cpu = ?, storage = ?, config = ?, os_version = ?, status = ?, suspended = ?, whitelisted = ?, shared_with = ?, suspension_history = ?, root_password = ?
                               WHERE id = ?''',
                            (uid, node_id, v['container_name'], v['ram'], v['cpu'], v['storage'], v['config'],
                             os_ver, v['status'], suspended_int, whitelisted_int, shared_json, history_json, root_password, v['id']))
    conn.commit(); conn.close()

def save_admin_data():
    conn = get_db(); cur = conn.cursor()
    cur.execute('DELETE FROM admins')
    for aid in admin_data['admins']:
        cur.execute('INSERT INTO admins (user_id) VALUES (?)', (aid,))
    conn.commit(); conn.close()

def get_user_allocation(user_id: str) -> int:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT allocated_ports FROM port_allocations WHERE user_id = ?', (user_id,))
    row = cur.fetchone(); conn.close()
    return row[0] if row else 0

def get_user_used_ports(user_id: str) -> int:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT COUNT(*) FROM port_forwards WHERE user_id = ?', (user_id,))
    row = cur.fetchone(); conn.close(); return row[0]

def allocate_ports(user_id: str, amount: int):
    conn = get_db(); cur = conn.cursor()
    cur.execute('INSERT OR REPLACE INTO port_allocations (user_id, allocated_ports) VALUES (?, COALESCE((SELECT allocated_ports FROM port_allocations WHERE user_id = ?), 0) + ?)',
                (user_id, user_id, amount))
    conn.commit(); conn.close()

def deallocate_ports(user_id: str, amount: int):
    conn = get_db(); cur = conn.cursor()
    cur.execute('UPDATE port_allocations SET allocated_ports = GREATEST(0, allocated_ports - ?) WHERE user_id = ?', (amount, user_id))
    conn.commit(); conn.close()

def get_available_host_port(node_id: int) -> Optional[int]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT host_port FROM port_forwards WHERE vps_container IN (SELECT container_name FROM vps WHERE node_id = ?)', (node_id,))
    used = set(r[0] for r in cur.fetchall()); conn.close()
    for _ in range(100):
        port = random.randint(20000, 50000)
        if port not in used:
            return port
    return None

async def create_port_forward(user_id: str, container: str, vps_port: int, node_id: int) -> Optional[int]:
    host_port = get_available_host_port(node_id)
    if not host_port:
        return None
    try:
        await execute_lxc(container, f"config device add {container} tcp_proxy_{host_port} proxy listen=tcp:0.0.0.0:{host_port} connect=tcp:127.0.0.1:{vps_port}", node_id=node_id)
        await execute_lxc(container, f"config device add {container} udp_proxy_{host_port} proxy listen=udp:0.0.0.0:{host_port} connect=udp:127.0.0.1:{vps_port}", node_id=node_id)
        conn = get_db(); cur = conn.cursor()
        cur.execute('INSERT INTO port_forwards (user_id, vps_container, vps_port, host_port, created_at) VALUES (?, ?, ?, ?, ?)',
                    (user_id, container, vps_port, host_port, datetime.now().isoformat()))
        conn.commit(); conn.close()
        return host_port
    except Exception as e:
        logger.error(f"Failed to create port forward: {e}")
        return None

async def remove_port_forward(forward_id: int, is_admin: bool = False) -> tuple[bool, Optional[str]]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT user_id, vps_container, host_port FROM port_forwards WHERE id = ?', (forward_id,))
    row = cur.fetchone()
    if not row:
        conn.close(); return False, None
    user_id, container, host_port = row
    node_id = find_node_id_for_container(container)
    try:
        await execute_lxc(container, f"config device remove {container} tcp_proxy_{host_port}", node_id=node_id)
        await execute_lxc(container, f"config device remove {container} udp_proxy_{host_port}", node_id=node_id)
        cur.execute('DELETE FROM port_forwards WHERE id = ?', (forward_id,))
        conn.commit(); conn.close()
        return True, user_id
    except Exception as e:
        logger.error(f"Failed to remove port forward {forward_id}: {e}")
        conn.close(); return False, None

def get_user_forwards(user_id: str) -> List[Dict]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM port_forwards WHERE user_id = ? ORDER BY created_at DESC', (user_id,))
    rows = cur.fetchall(); conn.close()
    return [dict(r) for r in rows]

async def recreate_port_forwards(container_name: str) -> int:
    node_id = find_node_id_for_container(container_name)
    readded = 0
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT vps_port, host_port FROM port_forwards WHERE vps_container = ?', (container_name,))
    for row in cur.fetchall():
        vps_port, host_port = row['vps_port'], row['host_port']
        try:
            await execute_lxc(container_name, f"config device add {container_name} tcp_proxy_{host_port} proxy listen=tcp:0.0.0.0:{host_port} connect=tcp:127.0.0.1:{vps_port}", node_id=node_id)
            await execute_lxc(container_name, f"config device add {container_name} udp_proxy_{host_port} proxy listen=udp:0.0.0.0:{host_port} connect=udp:127.0.0.1:{vps_port}", node_id=node_id)
            readded += 1
        except Exception as e:
            logger.error(f"Failed to re-add port forward {host_port}->{vps_port}: {e}")
    conn.close(); return readded

def find_node_id_for_container(container_name: str) -> int:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT node_id FROM vps WHERE container_name = ?', (container_name,))
    row = cur.fetchone(); conn.close()
    return row[0] if row else 1

init_db()
vps_data = get_vps_data()
admin_data = {'admins': get_admins()}
main_admin_ids = set(get_main_admins())
CPU_THRESHOLD = int(get_setting('cpu_threshold', 90))
RAM_THRESHOLD = int(get_setting('ram_threshold', 90))

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)
resource_monitor_active = True

def truncate_text(text, max_length=1024):
    if not text: return text
    if len(text) <= max_length: return text
    return text[:max_length-3] + "..."

def create_embed(title, description="", color=0x1a1a1a):
    embed = discord.Embed(
        title=truncate_text(f"🌟 {BOT_NAME} - {title}", 256),
        description=truncate_text(description, 4096),
        color=color,
        url=GITHUB_URL or None
    )
    embed.set_thumbnail(url=BRAND_ICON_URL)
    embed.set_footer(
        text=f"Made by {BOT_DEVELOPER} • {BOT_NAME} v{BOT_VERSION} • {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        icon_url=BRAND_ICON_URL
    )
    return embed

def add_field(embed, name, value, inline=False):
    embed.add_field(name=truncate_text(f"▸ {name}", 256), value=truncate_text(value, 1024), inline=inline)
    return embed

def create_success_embed(title, description=""): return create_embed(title, description, 0x00ff88)
def create_error_embed(title, description=""): return create_embed(title, description, 0xff3366)
def create_info_embed(title, description=""): return create_embed(title, description, 0x00ccff)
def create_warning_embed(title, description=""): return create_embed(title, description, 0xffaa00)

def is_admin():
    async def predicate(ctx):
        uid = str(ctx.author.id)
        if uid in main_admin_ids or uid in admin_data.get("admins", []):
            return True
        raise commands.CheckFailure("You need admin permissions to use this command. Contact support.")
    return commands.check(predicate)

def is_main_admin():
    async def predicate(ctx):
        if str(ctx.author.id) in main_admin_ids:
            return True
        raise commands.CheckFailure("Only a main admin can use this command.")
    return commands.check(predicate)

async def execute_lxc(container_name: str, command: str, timeout=120, node_id: Optional[int] = None):
    if node_id is None:
        node_id = find_node_id_for_container(container_name)
    node = get_node(node_id)
    if not node:
        raise Exception(f"Node {node_id} not found")
    full_command = f"lxc {command}"
    if node['is_local']:
        try:
            cmd = shlex.split(full_command)
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill(); await proc.wait()
                raise asyncio.TimeoutError(f"Command timed out after {timeout} seconds")
            if proc.returncode != 0:
                error = stderr.decode().strip() if stderr else "Command failed with no error output"
                raise Exception(f"Local LXC command failed: {error}\nCommand: {full_command}")
            return stdout.decode().strip() if stdout else True
        except asyncio.TimeoutError as te:
            logger.error(f"LXC command timed out: {full_command} - {te}"); raise
        except Exception as e:
            logger.error(f"LXC Error: {full_command} - {e}"); raise
    else:
        url = f"{node['url']}/api/execute"
        data = {"command": full_command}
        params = {"api_key": node["api_key"]}
        try:
            response = requests.post(url, json=data, params=params, timeout=timeout)
            response.raise_for_status()
            res = response.json()
            if res.get("returncode", 1) != 0:
                stderr = res.get("stderr", "Command failed")
                raise Exception(f"Remote LXC command failed on {node['name']}: {stderr}\nCommand: {full_command}")
            return res.get("stdout", True)
        except requests.exceptions.RequestException as e:
            logger.error(f"Remote LXC error on node {node['name']} ({url}): {e}")
            raise Exception(f"Remote execution failed on {node['name']}: {e}")

async def safe_start_container(container_name: str, node_id: int):
    try:
        await execute_lxc(container_name, f"start {container_name}", node_id=node_id)
    except Exception as e:
        err = str(e).lower()
        if "already running" in err or "is running" in err:
            logger.info(f"{container_name} already running.")
        else:
            raise

async def apply_lxc_config(container_name: str, node_id: int):
    try:
        await execute_lxc(container_name, f"config set {container_name} security.nesting true", node_id=node_id)
        await execute_lxc(container_name, f"config set {container_name} security.privileged true", node_id=node_id)
        await execute_lxc(container_name, f"config set {container_name} security.syscalls.intercept.mknod true", node_id=node_id)
        await execute_lxc(container_name, f"config set {container_name} security.syscalls.intercept.setxattr true", node_id=node_id)
        await execute_lxc(container_name, f"config set {container_name} linux.kernel_modules overlay,loop,nf_nat,ip_tables,ip6_tables,netlink_diag,br_netfilter", node_id=node_id)
        try:
            await execute_lxc(container_name, f"config device add {container_name} fuse unix-char path=/dev/fuse", node_id=node_id)
        except:
            pass
        raw = ("lxc.apparmor.profile = unconfined\n"
               "lxc.apparmor.allow_nesting = 1\n"
               "lxc.apparmor.allow_incomplete = 1\n\n"
               "lxc.cap.drop =\n"
               "lxc.cgroup.devices.allow = a\n"
               "lxc.cgroup2.devices.allow = a\n\n"
               "lxc.mount.auto = proc:rw sys:rw cgroup:rw shmounts:rw\n\n"
               "lxc.mount.entry = /dev/fuse dev/fuse none bind,create=file 0 0\n")
        await execute_lxc(container_name, f"config set {container_name} raw.lxc '{raw}'", node_id=node_id)
        logger.info(f"LXC permissions applied to {container_name}")
    except Exception as e:
        logger.error(f"Failed to apply LXC config to {container_name}: {e}")

async def apply_internal_permissions(container_name: str, node_id: int):
    try:
        await asyncio.sleep(8)
        commands = [
            "mkdir -p /etc/sysctl.d/",
            "echo 'net.ipv4.ip_unprivileged_port_start=0' > /etc/sysctl.d/99-custom.conf",
            "echo 'net.ipv4.ping_group_range=0 2147483647' >> /etc/sysctl.d/99-custom.conf",
            "echo 'fs.inotify.max_user_watches=524288' >> /etc/sysctl.d/99-custom.conf",
            "echo 'kernel.unprivileged_userns_clone=1' >> /etc/sysctl.d/99-custom.conf",
            "sysctl -p /etc/sysctl.d/99-custom.conf || true"
        ]
        for cmd in commands:
            try:
                await execute_lxc(container_name, f"exec {container_name} -- bash -c \"{cmd}\"", node_id=node_id)
            except Exception as ce:
                logger.warning(f"Command failed in {container_name}: {cmd} - {ce}")
    except Exception as e:
        logger.error(f"Failed to apply internal perms to {container_name}: {e}")

def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))

async def setup_ssh_access(container_name: str, node_id: int) -> str:
    password = generate_password()
    commands = [
        "DEBIAN_FRONTEND=noninteractive apt-get update -y",
        "DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-server",
        f"echo 'root:{password}' | chpasswd",
        "printf 'PermitRootLogin yes\\nPasswordAuthentication yes\\n\\n' | cat - /etc/ssh/sshd_config > /tmp/sshd_config.new && mv /tmp/sshd_config.new /etc/ssh/sshd_config",
        "mkdir -p /run/sshd",
        "systemctl enable ssh 2>/dev/null || systemctl enable sshd 2>/dev/null || true",
        "systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || service ssh restart 2>/dev/null || service sshd restart 2>/dev/null || true"
    ]
    for cmd in commands:
        try:
            await execute_lxc(container_name, f"exec {container_name} -- bash -c \"{cmd}\"", node_id=node_id, timeout=180)
        except Exception as ce:
            logger.warning(f"SSH setup command failed in {container_name}: {cmd} - {ce}")
    return password

PINGGY_LOG_PATH = "/root/.pinggy_tunnel.log"

def strip_ansi(text: str) -> str:
    return re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text or '')

def parse_pinggy_address(log_text: str) -> Optional[str]:
    if not log_text:
        return None
    clean = strip_ansi(log_text)
    m = re.search(r'tcp://([A-Za-z0-9\.\-]+):(\d+)', clean, re.IGNORECASE)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    m = re.search(r'([A-Za-z0-9\.\-]+\.pinggy\.(?:io|link|online)):(\d+)', clean, re.IGNORECASE)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    return None

async def _kill_pinggy_tunnel(container_name: str, node_id: int):
    kill_cmds = [
        "pkill -9 -f 'free.pinggy.io' || true",
        "pkill -9 -f 'pinggy' || true",
        "pkill -9 -f 'ssh.*443.*pinggy' || true",
        f"rm -f {PINGGY_LOG_PATH}",
    ]
    try:
        await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"{'; '.join(kill_cmds)}\"",
            node_id=node_id, timeout=30
        )
    except Exception as e:
        logger.warning(f"Pinggy: kill previous tunnel warning in {container_name}: {e}")

async def _start_pinggy_tunnel(container_name: str, node_id: int) -> bool:
    tunnel_cmd = (
        "setsid stdbuf -oL -eL nohup ssh -p 443 "
        "-o StrictHostKeyChecking=accept-new "
        "-o UserKnownHostsFile=/dev/null "
        "-o PasswordAuthentication=no "
        "-o BatchMode=yes "
        "-o ServerAliveInterval=30 "
        "-o ConnectTimeout=15 "
        "-R0:localhost:22 qr+tcp@free.pinggy.io "
        f"> {PINGGY_LOG_PATH} 2>&1 < /dev/null & echo $!"
    )
    try:
        out = await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"{tunnel_cmd}\"",
            node_id=node_id, timeout=30
        )
        logger.info(f"Pinggy: started tunnel pid output in {container_name}: {out}")
        return True
    except Exception as e:
        logger.error(f"Pinggy: failed to start tunnel in {container_name}: {e}")
        return False

async def establish_pinggy_tunnel(container_name: str, node_id: int, retries: int = 6, wait_seconds: int = 4) -> Optional[str]:
    try:
        await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"command -v ssh >/dev/null || "
            "(DEBIAN_FRONTEND=noninteractive apt-get update -y && "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-client)\"",
            node_id=node_id, timeout=180
        )
    except Exception as e:
        logger.warning(f"Pinggy: couldn't verify/install ssh client in {container_name}: {e}")

    await _kill_pinggy_tunnel(container_name, node_id)
    await asyncio.sleep(2)

    if not await _start_pinggy_tunnel(container_name, node_id):
        return None

    restarted = False
    for attempt in range(retries):
        await asyncio.sleep(wait_seconds)
        try:
            log_output = await execute_lxc(
                container_name,
                f"exec {container_name} -- bash -c \"cat {PINGGY_LOG_PATH} 2>/dev/null || true\"",
                node_id=node_id
            )
        except Exception:
            log_output = ""
        address = parse_pinggy_address(log_output if isinstance(log_output, str) else "")
        if address:
            logger.info(f"Pinggy: tunnel address for {container_name} = {address}")
            return address

        if not restarted:
            try:
                alive = await execute_lxc(
                    container_name,
                    f"exec {container_name} -- bash -c \"pgrep -f 'free.pinggy.io' >/dev/null && echo yes || echo no\"",
                    node_id=node_id
                )
                if isinstance(alive, str) and 'no' in alive.lower():
                    logger.warning(f"Pinggy: ssh process died in {container_name}, restarting tunnel...")
                    restarted = True
                    await _kill_pinggy_tunnel(container_name, node_id)
                    await asyncio.sleep(1)
                    await _start_pinggy_tunnel(container_name, node_id)
            except Exception:
                pass

    logger.warning(f"Pinggy: no tunnel address found for {container_name} after {retries} attempts")
    return None

# ===================== SSHX.IO HELPERS (FIXED) =====================
SSHX_LOG_PATH = "/root/.sshx_url.log"

async def _kill_sshx(container_name: str, node_id: int):
    # NOTE: pkill returns exit code 1 if no process found -> always append || true
    kill_cmd = (
        f"pkill -9 -f sshx >/dev/null 2>&1 || true; "
        f"pkill -9 -f 'sshx.io' >/dev/null 2>&1 || true; "
        f"rm -f {SSHX_LOG_PATH} 2>/dev/null || true; "
        f"true"
    )
    try:
        await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"{kill_cmd}\"",
            node_id=node_id, timeout=30
        )
    except Exception as e:
        logger.warning(f"SSHX: kill warning in {container_name}: {e}")

async def _start_sshx(container_name: str, node_id: int) -> bool:
    start_cmd = (
        f"setsid stdbuf -oL -eL nohup sshx "
        f"> {SSHX_LOG_PATH} 2>&1 < /dev/null & echo $!"
    )
    try:
        out = await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"{start_cmd}\"",
            node_id=node_id, timeout=30
        )
        logger.info(f"SSHX: started pid output in {container_name}: {out}")
        return True
    except Exception as e:
        logger.error(f"SSHX: failed to start in {container_name}: {e}")
        return False

async def establish_sshx(container_name: str, node_id: int, retries: int = 10, wait_seconds: int = 3) -> Optional[str]:
    # Ensure sshx binary exists
    try:
        await execute_lxc(
            container_name,
            f"exec {container_name} -- bash -c \"command -v sshx >/dev/null 2>&1\"",
            node_id=node_id, timeout=30
        )
    except Exception:
        logger.info(f"SSHX: installing sshx in {container_name}...")
        try:
            await execute_lxc(
                container_name,
                f"exec {container_name} -- bash -c \"command -v curl >/dev/null 2>&1 || (apt-get update -y && DEBIAN_FRONTEND=noninteractive apt-get install -y curl ca-certificates)\"",
                node_id=node_id, timeout=240
            )
        except Exception as e:
            logger.warning(f"SSHX: couldn't ensure curl in {container_name}: {e}")
        try:
            await execute_lxc(
                container_name,
                f"exec {container_name} -- bash -c \"curl -sSf https://sshx.io/get | sh\"",
                node_id=node_id, timeout=180
            )
        except Exception as e:
            logger.error(f"SSHX: install failed in {container_name}: {e}")
            return None

    await _kill_sshx(container_name, node_id)
    await asyncio.sleep(2)

    if not await _start_sshx(container_name, node_id):
        return None

    for _ in range(retries):
        await asyncio.sleep(wait_seconds)
        try:
            out = await execute_lxc(
                container_name,
                f"exec {container_name} -- bash -c \"cat {SSHX_LOG_PATH} 2>/dev/null || true\"",
                node_id=node_id
            )
        except Exception:
            out = ""
        clean = strip_ansi(out if isinstance(out, str) else "")
        m = re.search(r'https://sshx\.io/s/[A-Za-z0-9_-]+(?:#[A-Za-z0-9_,-]+)?', clean)
        if m:
            url = m.group(0)
            logger.info(f"SSHX: URL for {container_name} = {url}")
            return url

    logger.warning(f"SSHX: no URL found for {container_name} after {retries} attempts")
    return None

async def get_or_create_vps_role(guild):
    global VPS_USER_ROLE_ID
    me = guild.me
    if not me or not me.guild_permissions.manage_roles:
        return None
    role_name = f"{BOT_NAME} VPS User"
    if VPS_USER_ROLE_ID:
        role = guild.get_role(VPS_USER_ROLE_ID)
        if role and role < me.top_role:
            return role
        VPS_USER_ROLE_ID = None
    role = discord.utils.get(guild.roles, name=role_name)
    if role:
        if role >= me.top_role:
            try:
                await role.delete(reason="Role above bot, recreating")
            except discord.Forbidden:
                return None
            role = None
        else:
            VPS_USER_ROLE_ID = role.id
            return role
    try:
        role = await guild.create_role(name=role_name, color=discord.Color.dark_purple(),
                                       permissions=discord.Permissions.none(),
                                       reason=f"{BOT_NAME} VPS User role")
        await role.edit(position=me.top_role.position - 1)
        VPS_USER_ROLE_ID = role.id
        return role
    except Exception as e:
        logger.error(f"Failed to create VPS role: {e}")
        return None

def get_host_cpu_usage():
    try:
        if shutil.which("mpstat"):
            result = subprocess.run(['mpstat', '1', '1'], capture_output=True, text=True)
            for line in result.stdout.split('\n'):
                if 'all' in line and '%' in line:
                    parts = line.split()
                    return 100.0 - float(parts[-1])
        else:
            result = subprocess.run(['top', '-bn1'], capture_output=True, text=True)
            for line in result.stdout.split('\n'):
                if '%Cpu(s):' in line:
                    p = line.split()
                    return float(p[1])+float(p[3])+float(p[5])+float(p[9])+float(p[11])+float(p[13])+float(p[15])
        return 0.0
    except Exception as e:
        logger.error(f"Error getting CPU usage: {e}"); return 0.0

def get_host_ram_usage():
    try:
        result = subprocess.run(['free', '-m'], capture_output=True, text=True)
        lines = result.stdout.splitlines()
        if len(lines) > 1:
            mem = lines[1].split()
            total, used = int(mem[1]), int(mem[2])
            return (used / total * 100) if total > 0 else 0.0
        return 0.0
    except Exception as e:
        logger.error(f"Error getting RAM usage: {e}"); return 0.0

def get_host_disk_usage():
    try:
        r = subprocess.run(['df', '-h', '/'], capture_output=True, text=True)
        lines = r.stdout.splitlines()
        if len(lines) > 1:
            p = lines[1].split(); return f"{p[2]}/{p[1]} ({p[4]})"
        return "Unknown"
    except Exception:
        return "Unknown"

async def get_host_stats(node_id: int) -> Dict:
    node = get_node(node_id)
    if node['is_local']:
        return {"cpu": get_host_cpu_usage(), "ram": get_host_ram_usage(), "disk": get_host_disk_usage()}
    url = f"{node['url']}/api/get_host_stats"
    try:
        r = requests.get(url, params={"api_key": node["api_key"]}, timeout=10)
        r.raise_for_status()
        s = r.json(); s['disk'] = s.get('disk', 'Unknown'); return s
    except Exception as e:
        logger.error(f"Failed to get host stats from {node['name']}: {e}")
        return {"cpu": 0.0, "ram": 0.0, "disk": "Unknown"}

def resource_monitor():
    global resource_monitor_active
    backup_interval = 3600
    last_backup = time.time()
    while resource_monitor_active:
        try:
            for node in get_nodes():
                stats = asyncio.run(get_host_stats(node['id']))
                cpu, ram = stats['cpu'], stats['ram']
                logger.info(f"Node {node['name']}: CPU {cpu:.1f}%, RAM {ram:.1f}%")
                if cpu > CPU_THRESHOLD or ram > RAM_THRESHOLD:
                    logger.warning(f"Node {node['name']} exceeded thresholds.")
            if time.time() - last_backup > backup_interval:
                backup_name = f"vps_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
                try:
                    shutil.copy('vps.db', backup_name)
                    for ext in ('-wal', '-shm'):
                        if os.path.exists(f'vps.db{ext}'):
                            shutil.copy(f'vps.db{ext}', f"{backup_name}{ext}")
                    last_backup = time.time()
                except Exception as e:
                    logger.error(f"Failed to create DB backup: {e}")
            time.sleep(60)
        except Exception as e:
            logger.error(f"Error in resource monitor: {e}"); time.sleep(60)

monitor_thread = threading.Thread(target=resource_monitor, daemon=True)
monitor_thread.start()

async def get_container_stats(container_name: str, node_id: Optional[int] = None) -> Dict:
    if node_id is None:
        node_id = find_node_id_for_container(container_name)
    node = get_node(node_id)
    if node['is_local']:
        return {
            "status": await get_container_status_local(container_name),
            "cpu": await get_container_cpu_pct_local(container_name),
            "ram": await get_container_ram_local(container_name),
            "disk": await get_container_disk_local(container_name),
            "uptime": await get_container_uptime_local(container_name)
        }
    url = f"{node['url']}/api/get_container_stats"
    try:
        r = requests.post(url, json={"container": container_name}, params={"api_key": node["api_key"]})
        r.raise_for_status(); return r.json()
    except Exception as e:
        logger.error(f"Failed to get container stats from {node['name']}: {e}")
        return {"status": "unknown", "cpu": 0.0, "ram": {"used": 0, "total": 0, "pct": 0.0}, "disk": "Unknown", "uptime": "Unknown"}

async def get_container_status_local(container_name: str):
    try:
        proc = await asyncio.create_subprocess_exec("lxc", "info", container_name,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        for line in stdout.decode().splitlines():
            if line.startswith("Status: "):
                return line.split(": ", 1)[1].strip().lower()
        return "unknown"
    except Exception:
        return "unknown"

async def get_container_cpu_pct_local(container_name: str):
    try:
        proc = await asyncio.create_subprocess_exec("lxc", "exec", container_name, "--", "top", "-bn1",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        for line in stdout.decode().splitlines():
            if '%Cpu(s):' in line:
                p = line.split()
                return float(p[1])+float(p[3])+float(p[5])+float(p[9])+float(p[11])+float(p[13])+float(p[15])
        return 0.0
    except Exception as e:
        logger.error(f"Error getting CPU for {container_name}: {e}"); return 0.0

async def get_container_ram_local(container_name: str):
    try:
        proc = await asyncio.create_subprocess_exec("lxc", "exec", container_name, "--", "free", "-m",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        lines = stdout.decode().splitlines()
        if len(lines) > 1:
            parts = lines[1].split()
            total, used = int(parts[1]), int(parts[2])
            return {'used': used, 'total': total, 'pct': (used/total*100) if total else 0.0}
        return {'used': 0, 'total': 0, 'pct': 0.0}
    except Exception as e:
        logger.error(f"Error getting RAM for {container_name}: {e}")
        return {'used': 0, 'total': 0, 'pct': 0.0}

async def get_container_disk_local(container_name: str):
    try:
        proc = await asyncio.create_subprocess_exec("lxc", "exec", container_name, "--", "df", "-h", "/",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        for line in stdout.decode().splitlines():
            if '/dev/' in line and ' /' in line:
                p = line.split()
                if len(p) >= 5:
                    return f"{p[2]}/{p[1]} ({p[4]})"
        return "Unknown"
    except Exception:
        return "Unknown"

async def get_container_uptime_local(container_name: str):
    try:
        proc = await asyncio.create_subprocess_exec("lxc", "exec", container_name, "--", "uptime",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        return stdout.decode().strip() if stdout else "Unknown"
    except Exception:
        return "Unknown"

def get_uptime():
    try:
        return subprocess.run(['uptime'], capture_output=True, text=True).stdout.strip()
    except Exception:
        return "Unknown"

def get_default_storage_pool():
    try:
        r = subprocess.run(['lxc', 'storage', 'list', '--format', 'csv'], capture_output=True, text=True)
        lines = r.stdout.strip().split('\n')
        if lines and lines[0]:
            return lines[0].split(',')[0]
    except:
        pass
    return "default"

DEFAULT_STORAGE_POOL = os.getenv('DEFAULT_STORAGE_POOL', get_default_storage_pool())

@bot.event
async def on_ready():
    logger.info(f'{bot.user} connected to Discord!')
    await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=f"{BOT_NAME} | Made by {BOT_DEVELOPER}"))
    logger.info(f"{BOT_NAME} Bot is ready!")
    logger.info(f"Main Admins: {', '.join(main_admin_ids)}")

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(embed=create_error_embed("Missing Argument", f"Please check command usage with `{PREFIX}help`."))
    elif isinstance(error, commands.BadArgument):
        await ctx.send(embed=create_error_embed("Invalid Argument", "Please check your input and try again."))
    elif isinstance(error, commands.CheckFailure):
        await ctx.send(embed=create_error_embed("Access Denied", str(error) or "You need admin permissions."))
    elif isinstance(error, discord.NotFound):
        await ctx.send(embed=create_error_embed("Error", "The requested resource was not found. Please try again."))
    else:
        logger.error(f"Command error: {error}")
        await ctx.send(embed=create_error_embed("System Error", "An unexpected error occurred. Support has been notified."))

@bot.command(name='ping')
async def ping(ctx):
    await ctx.send(embed=create_success_embed("Pong!", f"{BOT_NAME} Bot latency: {round(bot.latency * 1000)}ms"))

@bot.command(name='uptime')
async def uptime(ctx):
    await ctx.send(embed=create_info_embed("Host Uptime", get_uptime()))

@bot.command(name='thresholds')
@is_admin()
async def thresholds(ctx):
    await ctx.send(embed=create_info_embed("Resource Thresholds", f"**CPU:** {CPU_THRESHOLD}%\n**RAM:** {RAM_THRESHOLD}%"))

@bot.command(name='set-threshold')
@is_admin()
async def set_threshold(ctx, cpu: int, ram: int):
    global CPU_THRESHOLD, RAM_THRESHOLD
    if cpu < 0 or ram < 0:
        await ctx.send(embed=create_error_embed("Invalid Thresholds", "Thresholds must be non-negative."))
        return
    CPU_THRESHOLD, RAM_THRESHOLD = cpu, ram
    set_setting('cpu_threshold', str(cpu)); set_setting('ram_threshold', str(ram))
    await ctx.send(embed=create_success_embed("Thresholds Updated", f"**CPU:** {cpu}%\n**RAM:** {ram}%"))

@bot.command(name='set-status')
@is_admin()
async def set_status(ctx, activity_type: str, *, name: str):
    types = {'playing': discord.ActivityType.playing, 'watching': discord.ActivityType.watching,
             'listening': discord.ActivityType.listening, 'streaming': discord.ActivityType.streaming}
    if activity_type.lower() not in types:
        await ctx.send(embed=create_error_embed("Invalid Type", "Valid types: playing, watching, listening, streaming"))
        return
    await bot.change_presence(activity=discord.Activity(type=types[activity_type.lower()], name=name))
    await ctx.send(embed=create_success_embed("Status Updated", f"Set to {activity_type}: {name}"))

@bot.command(name='ssh')
async def ssh_command(ctx, vps_number: int, user: discord.Member = None):
    requester_id = str(ctx.author.id)
    is_admin_user = requester_id in main_admin_ids or requester_id in admin_data.get("admins", [])
    if user is not None:
        if not is_admin_user:
            await ctx.send(embed=create_error_embed("Access Denied", "Only admins can target another user's VPS.")); return
        owner_id = str(user.id)
    else:
        owner_id = requester_id
    vps_list = vps_data.get(owner_id, [])
    if not vps_list:
        await ctx.send(embed=create_error_embed("No VPS Found", "No VPS found for that user.")); return
    if vps_number < 1 or vps_number > len(vps_list):
        await ctx.send(embed=create_error_embed("Invalid VPS Number", f"Choose 1-{len(vps_list)}.")); return
    target_vps = vps_list[vps_number - 1]
    if target_vps.get("suspended", False) and not is_admin_user:
        await ctx.send(embed=create_error_embed("VPS Suspended", "This VPS is suspended. Contact an admin.")); return
    container_name = target_vps["container_name"]
    root_password = target_vps.get("root_password", "")
    pinggy_address = target_vps.get("pinggy_address")
    emb = create_embed("🔑 SSH Access", f"SSH details for `{container_name}` (VPS #{vps_number})", 0x00ff88)
    if pinggy_address:
        th, tp = pinggy_address.split(":")
        add_field(emb, "Host", f"`{th}`", True)
        add_field(emb, "Port", f"`{tp}`", True)
        add_field(emb, "User", "`root`", True)
        add_field(emb, "Password", f"`{root_password}`", False)
        add_field(emb, "Command", f"```ssh root@{th} -p {tp}```", False)
    else:
        add_field(emb, "Tunnel", f"❌ No active SSH tunnel. Use the 🔌 Reconnect Tunnel button in `{PREFIX}manage` first.", False)
        add_field(emb, "Password", f"`{root_password}`", False)
    add_field(emb, "⚠️ Security", "Keep credentials private. Do not share.", False)
    delivered_dm = False
    try:
        await ctx.author.send(embed=emb); delivered_dm = True
    except discord.Forbidden:
        pass
    if delivered_dm:
        await ctx.send(embed=create_success_embed("SSH Sent", "Check your DMs for SSH details."))
    else:
        await ctx.send(embed=emb)

@bot.command(name='sshx')
async def sshx_command(ctx, vps_number: int, user: discord.Member = None):
    requester_id = str(ctx.author.id)
    is_admin_user = requester_id in main_admin_ids or requester_id in admin_data.get("admins", [])
    if user is not None:
        if not is_admin_user:
            await ctx.send(embed=create_error_embed("Access Denied", "Only admins can target another user's VPS.")); return
        owner_id = str(user.id)
    else:
        owner_id = requester_id
    vps_list = vps_data.get(owner_id, [])
    if not vps_list:
        await ctx.send(embed=create_error_embed("No VPS Found", "No VPS found for that user.")); return
    if vps_number < 1 or vps_number > len(vps_list):
        await ctx.send(embed=create_error_embed("Invalid VPS Number", f"Choose 1-{len(vps_list)}.")); return
    target_vps = vps_list[vps_number - 1]
    if target_vps.get("suspended", False) and not is_admin_user:
        await ctx.send(embed=create_error_embed("VPS Suspended", "This VPS is suspended. Contact an admin.")); return
    container_name = target_vps["container_name"]
    node_id = target_vps.get("node_id", 1)
    status_msg = await ctx.send(embed=create_info_embed("🖥️ SSHX (sshx.io)", f"Setting up sshx.io web terminal for `{container_name}`..."))
    try:
        url = await establish_sshx(container_name, node_id)
        if not url:
            await status_msg.edit(embed=create_error_embed("SSHX Failed", "Could not get sshx.io URL. Make sure VPS is running.")); return
        emb = create_embed("🖥️ SSHX — Web Terminal (sshx.io)", f"Interactive web terminal for `{container_name}` is ready.", 0x00ff88)
        add_field(emb, "Open in Browser", f"{url}", False)
        add_field(emb, "VPS", f"`{container_name}` (VPS #{vps_number})", True)
        add_field(emb, "⚠️ Security", "This link is temporary and gives full shell access. Do not share it.", False)
        delivered_dm = False
        try:
            await ctx.author.send(embed=emb); delivered_dm = True
        except discord.Forbidden:
            pass
        if delivered_dm:
            await status_msg.edit(embed=create_success_embed("SSHX Ready", f"Check your DMs for the sshx.io link for `{container_name}`."))
        else:
            await status_msg.edit(embed=emb)
    except Exception as e:
        logger.error(f"SSHX error for {container_name}: {e}")
        await status_msg.edit(embed=create_error_embed("SSHX Error", str(e)))

@bot.command(name='help')
async def help_command(ctx):
    uid = str(ctx.author.id)
    is_admin_user = uid in main_admin_ids or uid in admin_data.get("admins", [])
    P = PREFIX
    e = create_embed("Help", f"Prefix: `{P}`  •  Start with `{P}manage` to control your VPS.", 0x00ff88)
    add_field(e, "👤 User Commands", "\n".join([
        f"`{P}manage` — control panel (start/stop, SSH, 🖥️ SSHX, ports)",
        f"`{P}myvps` — your VPS dashboard",
        f"`{P}ssh <n>` — SSH login details (sent in DM)",
        f"`{P}sshx <n>` — 🖥️ browser terminal via sshx.io (sent in DM)",
        f"`{P}ports` — port forwarding",
        f"`{P}share-user @user <n>` / `{P}share-ruser @user <n>` — share / revoke access",
        f"`{P}manage-shared @owner <n>` — manage a VPS shared with you",
        f"`{P}relocate` — 🔄 move your VPS from another bot (SVM, EVM, ...) to {BOT_NAME}",
        f"`{P}ping` • `{P}uptime`",
    ]), False)
    if is_admin_user:
        add_field(e, "🛡️ Admin Commands", "\n".join([
            f"`{P}create <ram> <cpu> <disk> @user` — create a VPS",
            f"`{P}vps-list` • `{P}list-all` • `{P}lxc-list` — list VPS / containers",
            f"`{P}delete-vps` • `{P}add-resources` — delete / upgrade a VPS",
            f"`{P}ports-add-user` • `{P}ports-remove-user` • `{P}ports-revoke` — port quotas",
            f"`{P}status` • `{P}status-summary` • `{P}thresholds` • `{P}set-threshold` • `{P}set-status`",
            f"`{P}admin-add` • `{P}admin-remove` • `{P}add-admin` — admin management",
            f"`{P}inactivity` — inactive-VPS cleanup (on/off/set/run/list/notify/cancel/exempt)",
            f"`{P}relocate [@user]` • `{P}relocate <container> @user` — relocate VPS from other bots",
        ]), False)
    await ctx.send(embed=e)

@bot.command(name="myvps")
async def my_vps(ctx):
    user_id = str(ctx.author.id)
    vps_list = vps_data.get(user_id, [])
    if not vps_list:
        embed = create_error_embed("❌ No VPS Found", f"You don't have any **{BOT_NAME} VPS** yet.")
        embed.add_field(name="🚀 Quick Actions", value=f"• `{PREFIX}manage` – Manage VPS\n• Contact an admin to request a VPS", inline=False)
        await ctx.send(embed=embed); return
    embed = create_info_embed(title="🖥️ My VPS Dashboard", description="Your personal VPS overview")
    total_vps = len(vps_list); running = suspended = whitelisted = 0; cards = []
    for i, v in enumerate(vps_list, 1):
        node = get_node(v.get("node_id"))
        node_name = node["name"] if node else "Unknown"
        if v.get("suspended"): status = "⛔ SUSPENDED"; suspended += 1
        elif v.get("status") == "running": status = "🟢 RUNNING"; running += 1
        else: status = "🔴 STOPPED"
        if v.get("whitelisted"): whitelisted += 1
        cards.append(f"**{i}.** `{v['container_name']}`\n{status} • `{v.get('config','Custom')}`\n"
                     f"⚙️ `{v.get('ram','0GB')}` RAM • `{v.get('cpu','0')}` CPU • `{v.get('storage','0GB')}` Disk\n📍 Node: `{node_name}`")
    embed.add_field(name="📊 Summary", value=f"🖥️ `{total_vps}` VPS\n🟢 `{running}` Running\n⛔ `{suspended}` Suspended\n✅ `{whitelisted}` Whitelisted", inline=True)
    embed.add_field(name="⚡ Quick Actions", value=f"`{PREFIX}manage`\n`{PREFIX}ssh 1`\n`{PREFIX}sshx 1`", inline=True)
    embed.add_field(name="🧭 Tip", value="Use **manage** to control your VPS", inline=True)
    txt = "\n\n".join(cards)
    for i in range(0, len(txt), 1024):
        embed.add_field(name="🖥️ Your VPS", value=txt[i:i+1024], inline=False)
    embed.set_footer(text=f"Made by {BOT_DEVELOPER} • {BOT_NAME}" + (f" • {GITHUB_URL}" if GITHUB_URL else ""), icon_url=BRAND_ICON_URL)
    embed.timestamp = ctx.message.created_at
    await ctx.send(embed=embed)

@bot.command(name='lxc-list')
@is_admin()
async def lxc_list(ctx, node_id: int = 1):
    try:
        result = await execute_lxc("", "list", node_id=node_id)
        node = get_node(node_id)
        await ctx.send(embed=create_info_embed(f"LXC Containers List on {node['name']}", result))
    except Exception as e:
        await ctx.send(embed=create_error_embed("Error", str(e)))

class NodeSelectView(discord.ui.View):
    def __init__(self, ram, cpu, disk, user, ctx):
        super().__init__(timeout=300)
        self.ram, self.cpu, self.disk, self.user, self.ctx = ram, cpu, disk, user, ctx
        options = []
        for n in get_nodes():
            cc = get_current_vps_count(n['id'])
            if cc < n['total_vps']:
                options.append(discord.SelectOption(label=n['name'], value=str(n['id']),
                                                    description=f"{n['location']} - Available: {n['total_vps']-cc}"))
        if not options:
            self.add_item(discord.ui.Select(placeholder="No available nodes", disabled=True))
        else:
            self.select = discord.ui.Select(placeholder="Select a Node for the VPS", options=options)
            self.select.callback = self.select_node
            self.add_item(self.select)
    async def select_node(self, interaction):
        if str(interaction.user.id) != str(self.ctx.author.id):
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "Only command author."), ephemeral=True); return
        node_id = int(self.select.values[0]); self.select.disabled = True
        await interaction.response.edit_message(view=self)
        os_view = OSSelectView(self.ram, self.cpu, self.disk, self.user, self.ctx, node_id)
        await interaction.followup.send(embed=create_info_embed("Select OS", "Choose OS."), view=os_view)

class OSSelectView(discord.ui.View):
    def __init__(self, ram, cpu, disk, user, ctx, node_id):
        super().__init__(timeout=300)
        self.ram, self.cpu, self.disk, self.user, self.ctx, self.node_id = ram, cpu, disk, user, ctx, node_id
        self.select = discord.ui.Select(placeholder="Select an OS", options=[discord.SelectOption(label=o["label"], value=o["value"]) for o in OS_OPTIONS])
        self.select.callback = self.select_os; self.add_item(self.select)
    async def select_os(self, interaction):
        if str(interaction.user.id) != str(self.ctx.author.id):
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "Only command author."), ephemeral=True); return
        os_version = self.select.values[0]; self.select.disabled = True
        await interaction.response.edit_message(embed=create_info_embed("Creating VPS", f"Deploying {os_version}..."), view=self)
        uid = str(self.user.id); vps_data.setdefault(uid, [])
        vps_count = len(vps_data[uid]) + 1
        cname = f"{BOT_NAME.lower().replace(' ', '-')}-vps-{uid}-{vps_count}"
        try:
            await execute_lxc(cname, f"init {os_version} {cname} -s {DEFAULT_STORAGE_POOL}", node_id=self.node_id)
            await execute_lxc(cname, f"config set {cname} limits.memory {self.ram*1024}MB", node_id=self.node_id)
            await execute_lxc(cname, f"config set {cname} limits.cpu {self.cpu}", node_id=self.node_id)
            await execute_lxc(cname, f"config device set {cname} root size={self.disk}GB", node_id=self.node_id)
            await apply_lxc_config(cname, self.node_id)
            await safe_start_container(cname, self.node_id)
            await apply_internal_permissions(cname, self.node_id)
            root_password = await setup_ssh_access(cname, self.node_id)
            pinggy_address = await establish_pinggy_tunnel(cname, self.node_id)
            config_str = f"{self.ram}GB RAM / {self.cpu} CPU / {self.disk}GB Disk"
            vps_info = {"container_name": cname, "node_id": self.node_id, "ram": f"{self.ram}GB", "cpu": str(self.cpu),
                        "storage": f"{self.disk}GB", "config": config_str, "os_version": os_version, "status": "running",
                        "suspended": False, "whitelisted": False, "suspension_history": [],
                        "created_at": datetime.now().isoformat(), "shared_with": [], "root_password": root_password,
                        "pinggy_address": pinggy_address, "id": None}
            vps_data[uid].append(vps_info); save_vps_data()
            if self.ctx.guild:
                r = await get_or_create_vps_role(self.ctx.guild)
                if r:
                    try: await self.user.add_roles(r, reason=f"{BOT_NAME} VPS ownership")
                    except discord.Forbidden: pass
            s = create_success_embed("VPS Created Successfully")
            add_field(s, "Owner", self.user.mention, True); add_field(s, "VPS ID", f"#{vps_count}", True)
            add_field(s, "Container", f"`{cname}`", True); add_field(s, "Node", get_node(self.node_id)['name'], True)
            add_field(s, "Resources", f"**RAM:** {self.ram}GB\n**CPU:** {self.cpu} Cores\n**Storage:** {self.disk}GB", False)
            add_field(s, "OS", os_version, True)
            await interaction.followup.send(embed=s)
            dm = create_success_embed("VPS Created!", "Your VPS has been deployed!")
            add_field(dm, "VPS Details", f"**VPS ID:** #{vps_count}\n**Container:** `{cname}`\n**Config:** {config_str}\n**OS:** {os_version}", False)
            if pinggy_address:
                th, tp = pinggy_address.split(":")
                add_field(dm, "🔑 SSH Login", f"**Host:** `{th}`\n**Port:** `{tp}`\n**User:** `root`\n**Password:** `{root_password}`\n\n```ssh root@{th} -p {tp}```", False)
            else:
                add_field(dm, "🔑 Root Password", f"`{root_password}`\n⚠️ SSH tunnel failed — use `{PREFIX}manage` → 🔌 Reconnect Tunnel or `{PREFIX}sshx {vps_count}`.", False)
            add_field(dm, "🖥️ SSHX (Web Terminal)", f"No SSH client needed — run `{PREFIX}sshx {vps_count}` or press 🖥️ SSHX in `{PREFIX}manage` for a browser terminal link.", False)
            try: await self.user.send(embed=dm)
            except discord.Forbidden: await self.ctx.send(embed=create_info_embed("DM Failed", f"Couldn't DM {self.user.mention}."))
        except Exception as e:
            await interaction.followup.send(embed=create_error_embed("Creation Failed", str(e)))

@bot.command(name='create')
@is_admin()
async def create_vps(ctx, ram: int, cpu: int, disk: int, user: discord.Member):
    if ram <= 0 or cpu <= 0 or disk <= 0:
        await ctx.send(embed=create_error_embed("Invalid Specs", "Must be positive integers.")); return
    view = NodeSelectView(ram, cpu, disk, user, ctx)
    await ctx.send(embed=create_info_embed("VPS Creation", f"Creating for {user.mention}.\nSelect node."), view=view)

class ReinstallOSSelectView(discord.ui.View):
    def __init__(self, parent_view, container_name, owner_id, actual_idx, ram_gb, cpu, storage_gb, node_id):
        super().__init__(timeout=300)
        self.parent_view, self.container_name, self.owner_id = parent_view, container_name, owner_id
        self.actual_idx, self.ram_gb, self.cpu, self.storage_gb, self.node_id = actual_idx, ram_gb, cpu, storage_gb, node_id
        self.select = discord.ui.Select(placeholder="Select OS", options=[discord.SelectOption(label=o["label"], value=o["value"]) for o in OS_OPTIONS])
        self.select.callback = self.select_os; self.add_item(self.select)
    async def select_os(self, interaction):
        os_version = self.select.values[0]; self.select.disabled = True
        await interaction.response.edit_message(embed=create_info_embed("Reinstalling", f"Deploying {os_version}..."), view=self)
        try:
            await execute_lxc(self.container_name, f"init {os_version} {self.container_name} -s {DEFAULT_STORAGE_POOL}", node_id=self.node_id)
            await execute_lxc(self.container_name, f"config set {self.container_name} limits.memory {self.ram_gb*1024}MB", node_id=self.node_id)
            await execute_lxc(self.container_name, f"config set {self.container_name} limits.cpu {self.cpu}", node_id=self.node_id)
            await execute_lxc(self.container_name, f"config device set {self.container_name} root size={self.storage_gb}GB", node_id=self.node_id)
            await apply_lxc_config(self.container_name, self.node_id)
            await execute_lxc(self.container_name, f"start {self.container_name}", node_id=self.node_id)
            await apply_internal_permissions(self.container_name, self.node_id)
            root_password = await setup_ssh_access(self.container_name, self.node_id)
            pinggy_address = await establish_pinggy_tunnel(self.container_name, self.node_id)
            t = vps_data[self.owner_id][self.actual_idx]
            t["os_version"] = os_version; t["status"] = "running"; t["suspended"] = False
            t["created_at"] = datetime.now().isoformat(); t["root_password"] = root_password; t["pinggy_address"] = pinggy_address
            t["config"] = f"{self.ram_gb}GB RAM / {self.cpu} CPU / {self.storage_gb}GB Disk"
            save_vps_data()
            s = create_success_embed("Reinstall Complete", f"VPS `{self.container_name}` reinstalled!")
            await interaction.followup.send(embed=s, ephemeral=True)
            try:
                ou = await bot.fetch_user(int(self.owner_id))
                dm = create_success_embed("VPS Reinstalled!", f"Your VPS `{self.container_name}` was reinstalled. SSH password changed.")
                if pinggy_address:
                    th, tp = pinggy_address.split(":")
                    add_field(dm, "🔑 SSH Login", f"**Host:** `{th}`\n**Port:** `{tp}`\n**User:** `root`\n**Password:** `{root_password}`\n\n```ssh root@{th} -p {tp}```", False)
                else:
                    add_field(dm, "🔑 Root Password", f"`{root_password}`", False)
                await ou.send(embed=dm)
            except Exception: pass
            self.stop()
        except Exception as e:
            await interaction.followup.send(embed=create_error_embed("Reinstall Failed", str(e)), ephemeral=True); self.stop()

class ManageView(discord.ui.View):
    def __init__(self, user_id, vps_list, is_shared=False, owner_id=None, is_admin=False, actual_index=None):
        super().__init__(timeout=300)
        self.user_id, self.vps_list, self.selected_index = user_id, vps_list[:], None
        self.is_shared, self.owner_id, self.is_admin, self.actual_index = is_shared, owner_id or user_id, is_admin, actual_index
        self.indices = list(range(len(vps_list)))
        if is_shared and actual_index is None: raise ValueError("actual_index required")
        if len(vps_list) > 1:
            opts = [discord.SelectOption(label=f"VPS {i+1} ({v.get('config','Custom')})",
                                          description=f"Status: {v.get('status','unknown')}", value=str(i))
                    for i, v in enumerate(vps_list)]
            self.select = discord.ui.Select(placeholder="Select a VPS", options=opts)
            self.select.callback = self.select_vps; self.add_item(self.select)
            self.initial_embed = create_embed("VPS Management", "Select a VPS from dropdown.")
            add_field(self.initial_embed, "Available VPS", "\n".join(f"**VPS {i+1}:** `{v['container_name']}` - `{v.get('status','unknown').upper()}`" for i, v in enumerate(vps_list)))
        else:
            self.selected_index = 0; self.initial_embed = None; self.add_action_buttons()
    async def get_initial_embed(self):
        if self.initial_embed is None:
            self.initial_embed = await self.create_vps_embed(self.selected_index)
        return self.initial_embed
    async def create_vps_embed(self, index):
        v = self.vps_list[index]
        node = get_node(v['node_id']); node_name = node['name'] if node else "Unknown"
        status = v.get('status','unknown'); suspended = v.get('suspended', False); whitelisted = v.get('whitelisted', False)
        color = 0x00ff88 if status=='running' and not suspended else 0xffaa00 if suspended else 0xff3366
        cname = v['container_name']
        stats = await get_container_stats(cname, v['node_id'])
        st = stats['status'].upper() + (" (SUSPENDED)" if suspended else "") + (" (WHITELISTED)" if whitelisted else "")
        owner_text = ""
        if self.is_admin and self.owner_id != self.user_id:
            try:
                ou = await bot.fetch_user(int(self.owner_id)); owner_text = f"\n**Owner:** {ou.mention}"
            except: owner_text = f"\n**Owner ID:** {self.owner_id}"
        e = create_embed(f"VPS Management - VPS {index+1}", f"Managing `{cname}` on node {node_name}{owner_text}", color)
        ri = (f"**Config:** {v.get('config','Custom')}\n**Status:** `{st}`\n**RAM:** {v['ram']}\n"
              f"**CPU:** {v['cpu']} Cores\n**Storage:** {v['storage']}\n**OS:** {v.get('os_version','ubuntu:22.04')}\n**Uptime:** {stats['uptime']}")
        add_field(e, "📊 Allocated Resources", ri)
        if suspended: add_field(e, "⚠️ Suspended", "Contact admin to unsuspend." + (" This VPS is scheduled for deletion due to inactivity — press ✅ Keep my VPS in the DM we sent you to cancel." if _has_scheduled_notice(str(self.owner_id)) else ""))
        if whitelisted: add_field(e, "✅ Whitelisted", "Exempt from auto-suspension.")
        add_field(e, "📈 Live Usage", f"**CPU:** {stats['cpu']:.1f}%\n**Memory:** {stats['ram']['used']}/{stats['ram']['total']} MB ({stats['ram']['pct']:.1f}%)\n**Disk:** {stats['disk']}")
        pa = v.get('pinggy_address')
        if pa:
            th, tp = pa.split(":")
            add_field(e, "🔌 SSH Tunnel", f"**Host:** `{th}`\n**Port:** `{tp}`\n```ssh root@{th} -p {tp}```")
        else:
            add_field(e, "🔌 SSH Tunnel", f"No active tunnel. Use 🔌 Reconnect Tunnel or `{PREFIX}sshx`.")
        add_field(e, "🎮 Controls", f"Use the buttons below or `{PREFIX}ssh <n>` / `{PREFIX}sshx <n>`.")
        return e
    def add_action_buttons(self):
        if not self.is_shared and not self.is_admin:
            b = discord.ui.Button(label="🔄 Reinstall", style=discord.ButtonStyle.danger)
            b.callback = lambda i: self.action_callback(i, 'reinstall'); self.add_item(b)
        for label, style, act in [("▶ Start", discord.ButtonStyle.success, 'start'),
                                   ("⏸ Stop", discord.ButtonStyle.secondary, 'stop'),
                                   ("🔑 SSH", discord.ButtonStyle.primary, 'tmate'),
                                   ("🖥️ SSHX", discord.ButtonStyle.primary, 'sshx'),
                                   ("📊 Stats", discord.ButtonStyle.secondary, 'stats')]:
            b = discord.ui.Button(label=label, style=style)
            b.callback = lambda i, a=act: self.action_callback(i, a); self.add_item(b)
        if not self.is_shared:
            for label, style, act in [("➕ Add Port", discord.ButtonStyle.primary, 'addport'),
                                       ("🔐 Change Password", discord.ButtonStyle.danger, 'changepass'),
                                       ("🔌 Reconnect Tunnel", discord.ButtonStyle.primary, 'reconnect_tunnel')]:
                b = discord.ui.Button(label=label, style=style)
                b.callback = lambda i, a=act: self.action_callback(i, a); self.add_item(b)
    async def select_vps(self, interaction):
        if str(interaction.user.id) != self.user_id and not self.is_admin:
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "Not your VPS!"), ephemeral=True); return
        self.selected_index = int(self.select.values[0])
        await interaction.response.defer()
        self.clear_items(); self.add_action_buttons()
        await interaction.edit_original_response(embed=await self.create_vps_embed(self.selected_index), view=self)
    async def action_callback(self, interaction, action):
        if str(interaction.user.id) != self.user_id and not self.is_admin:
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "Not your VPS!"), ephemeral=True); return
        if self.selected_index is None:
            await interaction.response.send_message(embed=create_error_embed("No VPS Selected", "Select a VPS first."), ephemeral=True); return
        actual_idx = self.actual_index if self.is_shared else self.indices[self.selected_index]
        v = vps_data[self.owner_id][actual_idx]
        if self.is_shared or str(interaction.user.id) == str(self.owner_id):
            touch_activity(v['container_name'])
        suspended = v.get('suspended', False)
        if suspended and not self.is_admin and action != 'stats':
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "VPS is suspended."), ephemeral=True); return
        cname, node_id = v["container_name"], v['node_id']
        if action == 'stats':
            stats = await get_container_stats(cname, node_id)
            se = create_info_embed("📈 Live Statistics", f"`{cname}`")
            add_field(se, "Status", f"`{stats['status'].upper()}`", True)
            add_field(se, "CPU", f"{stats['cpu']:.1f}%", True)
            add_field(se, "Memory", f"{stats['ram']['used']}/{stats['ram']['total']} MB ({stats['ram']['pct']:.1f}%)", True)
            add_field(se, "Disk", stats['disk'], True); add_field(se, "Uptime", stats['uptime'], True)
            await interaction.response.send_message(embed=se, ephemeral=True); return
        if action == 'reinstall':
            if self.is_shared or self.is_admin:
                await interaction.response.send_message(embed=create_error_embed("Access Denied", "Only owner can reinstall!"), ephemeral=True); return
            ram_gb = int(v['ram'].replace('GB','')); cpu = int(v['cpu']); storage_gb = int(v['storage'].replace('GB',''))
            ce = create_warning_embed("Reinstall Warning", f"⚠️ Erases all data on `{cname}`. Continue?")
            class CV(discord.ui.View):
                def __init__(self):
                    super().__init__(timeout=60)
                @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
                async def confirm(self, inter, item):
                    await inter.response.defer(ephemeral=True)
                    try:
                        await inter.followup.send(embed=create_info_embed("Deleting", f"Removing `{cname}`..."), ephemeral=True)
                        await execute_lxc(cname, f"delete {cname} --force", node_id=node_id)
                        osv = ReinstallOSSelectView(self, cname, self.owner_id, actual_idx, ram_gb, cpu, storage_gb, node_id)
                        await inter.followup.send(embed=create_info_embed("Select OS", "Choose OS."), view=osv, ephemeral=True)
                    except Exception as e:
                        await inter.followup.send(embed=create_error_embed("Delete Failed", str(e)), ephemeral=True)
                @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
                async def cancel(self, inter, item):
                    await inter.response.edit_message(embed=await self.parent.create_vps_embed(self.parent.selected_index), view=self.parent)
            cv = CV()
            await interaction.response.send_message(embed=ce, view=cv, ephemeral=True); return
        if action == 'addport':
            owner_id = self.owner_id
            class APM(discord.ui.Modal, title="Add Port Forward"):
                vps_port_input = discord.ui.TextInput(label="VPS Port (1-65535)", placeholder="e.g. 8080", max_length=5)
                async def on_submit(self, mi):
                    await mi.response.defer(ephemeral=True)
                    try:
                        vp = int(self.vps_port_input.value)
                        if vp < 1 or vp > 65535: raise ValueError
                    except ValueError:
                        await mi.followup.send(embed=create_error_embed("Invalid Port", "1-65535 only."), ephemeral=True); return
                    allocated = get_user_allocation(owner_id); used = get_user_used_ports(owner_id)
                    if used >= allocated:
                        await mi.followup.send(embed=create_error_embed("Quota Exceeded", f"Allocated: {allocated}, Used: {used}."), ephemeral=True); return
                    hp = await create_port_forward(owner_id, cname, vp, node_id)
                    if hp:
                        pub = get_public_ip()
                        se = create_success_embed("Port Forward Created", f"VPS port `{vp}` → host `{hp}` (TCP & UDP).")
                        add_field(se, "Access", f"`{pub}:{hp}` → VPS:{vp}", False)
                        await mi.followup.send(embed=se, ephemeral=True)
                    else:
                        await mi.followup.send(embed=create_error_embed("Failed", "Could not assign port."), ephemeral=True)
            await interaction.response.send_modal(APM()); return
        await interaction.response.defer(ephemeral=True)
        if suspended: v['suspended'] = False; save_vps_data()
        if action == 'start':
            try:
                await safe_start_container(cname, node_id); v["status"] = "running"; save_vps_data()
                await apply_internal_permissions(cname, node_id)
                readded = await recreate_port_forwards(cname)
                await interaction.followup.send(embed=create_success_embed("VPS Started", f"`{cname}` running. Port forwards re-added: {readded}"), ephemeral=True)
            except Exception as e:
                await interaction.followup.send(embed=create_error_embed("Start Failed", str(e)), ephemeral=True)
        elif action == 'stop':
            try:
                await execute_lxc(cname, f"stop {cname}", timeout=120, node_id=node_id)
                v["status"] = "stopped"; save_vps_data()
                await interaction.followup.send(embed=create_success_embed("VPS Stopped", f"`{cname}` stopped."), ephemeral=True)
            except Exception as e:
                await interaction.followup.send(embed=create_error_embed("Stop Failed", str(e)), ephemeral=True)
        elif action == 'tmate':
            if suspended:
                await interaction.followup.send(embed=create_error_embed("Access Denied", "Suspended."), ephemeral=True); return
            root_password = v.get("root_password", "")
            pinggy_address = v.get("pinggy_address")
            emb = create_embed("🔑 SSH Access", f"SSH details for `{cname}`", 0x00ff88)
            if pinggy_address:
                th, tp = pinggy_address.split(":")
                add_field(emb, "Host", f"`{th}`", True)
                add_field(emb, "Port", f"`{tp}`", True)
                add_field(emb, "User", "`root`", True)
                add_field(emb, "Password", f"`{root_password}`", False)
                add_field(emb, "Command", f"```ssh root@{th} -p {tp}```", False)
            else:
                add_field(emb, "Tunnel", "❌ No active tunnel. Use 🔌 Reconnect Tunnel.", False)
                add_field(emb, "Password", f"`{root_password}`", False)
            try:
                await interaction.user.send(embed=emb)
                await interaction.followup.send(embed=create_success_embed("SSH Sent", "Check your DMs!"), ephemeral=True)
            except discord.Forbidden:
                await interaction.followup.send(embed=emb, ephemeral=True)
        elif action == 'sshx':
            if suspended:
                await interaction.followup.send(embed=create_error_embed("Access Denied", "Suspended."), ephemeral=True); return
            await interaction.followup.send(embed=create_info_embed("🖥️ SSHX Starting", f"Setting up sshx.io for `{cname}` (up to ~30s)..."), ephemeral=True)
            try:
                url = await establish_sshx(cname, node_id)
                if not url:
                    await interaction.followup.send(embed=create_error_embed("SSHX Failed", "Could not get sshx.io URL. Make sure VPS is running."), ephemeral=True); return
                emb = create_embed("🖥️ SSHX — Web Terminal (sshx.io)", f"Interactive web terminal for `{cname}` is ready.", 0x00ff88)
                add_field(emb, "Open in Browser", f"{url}", False)
                add_field(emb, "VPS", f"`{cname}`", True)
                add_field(emb, "⚠️ Security", "This link is temporary and gives full shell access. Do not share it.", False)
                try:
                    await interaction.user.send(embed=emb)
                    await interaction.followup.send(embed=create_success_embed("SSHX Ready", "Check your DMs for the sshx.io link!"), ephemeral=True)
                except discord.Forbidden:
                    await interaction.followup.send(embed=emb, ephemeral=True)
            except Exception as e:
                await interaction.followup.send(embed=create_error_embed("SSHX Error", str(e)), ephemeral=True)
        elif action == 'changepass':
            try:
                np = generate_password()
                await execute_lxc(cname, f"exec {cname} -- bash -c \"echo 'root:{np}' | chpasswd\"", node_id=node_id, timeout=60)
                v['root_password'] = np; save_vps_data()
                try:
                    ou = await bot.fetch_user(int(self.owner_id))
                    dm = create_success_embed("🔐 Password Changed", f"`{cname}` root password changed.")
                    add_field(dm, "New Password", f"`{np}`", False); await ou.send(embed=dm)
                    await interaction.followup.send(embed=create_success_embed("Password Changed", "Check DMs!"), ephemeral=True)
                except discord.Forbidden:
                    await interaction.followup.send(embed=create_success_embed("Password Changed", f"New: `{np}`"), ephemeral=True)
            except Exception as e:
                await interaction.followup.send(embed=create_error_embed("Password Change Failed", str(e)), ephemeral=True)
        elif action == 'reconnect_tunnel':
            try:
                await interaction.followup.send(embed=create_info_embed("Reconnecting", "Setting up fresh tunnel (up to ~30s)..."), ephemeral=True)
                new_addr = await establish_pinggy_tunnel(cname, node_id)
                v['pinggy_address'] = new_addr; save_vps_data()
                if new_addr:
                    th, tp = new_addr.split(":")
                    try:
                        ou = await bot.fetch_user(int(self.owner_id))
                        dm = create_success_embed("🔌 Tunnel Reconnected", f"Fresh tunnel for `{cname}`.")
                        add_field(dm, "🔑 SSH Login", f"**Host:** `{th}`\n**Port:** `{tp}`\n**User:** `root`\n```ssh root@{th} -p {tp}```")
                        await ou.send(embed=dm)
                        await interaction.followup.send(embed=create_success_embed("Tunnel Reconnected", "Check DMs!"), ephemeral=True)
                    except discord.Forbidden:
                        await interaction.followup.send(embed=create_success_embed("Tunnel Reconnected", f"**Host:** `{th}`\n**Port:** `{tp}`"), ephemeral=True)
                else:
                    await interaction.followup.send(embed=create_error_embed("Reconnect Failed", "Could not establish tunnel."), ephemeral=True)
            except Exception as e:
                await interaction.followup.send(embed=create_error_embed("Reconnect Failed", str(e)), ephemeral=True)
        await interaction.edit_original_response(embed=await self.create_vps_embed(self.selected_index), view=self)

@bot.command(name='manage')
async def manage_vps(ctx, user: discord.Member = None):
    if user:
        if str(ctx.author.id) not in main_admin_ids and str(ctx.author.id) not in admin_data.get("admins", []):
            await ctx.send(embed=create_error_embed("Access Denied", "Only admins manage other users' VPS.")); return
        uid = str(user.id); vl = vps_data.get(uid, [])
        if not vl:
            await ctx.send(embed=create_error_embed("No VPS Found", f"{user.mention} has none.")); return
        view = ManageView(str(ctx.author.id), vl, is_admin=True, owner_id=uid)
        await ctx.send(embed=create_info_embed(f"Managing {user.name}'s VPS", f"Managing for {user.mention}"), view=view)
    else:
        uid = str(ctx.author.id); vl = vps_data.get(uid, [])
        if not vl:
            e = create_error_embed("No VPS Found", f"You don't have any {BOT_NAME} VPS.")
            add_field(e, "Quick Actions", f"`{PREFIX}manage`; Contact admin"); await ctx.send(embed=e); return
        view = ManageView(uid, vl)
        await ctx.send(embed=await view.get_initial_embed(), view=view)

async def get_node_status(node_id: int) -> str:
    node = get_node(node_id)
    if not node: return "❓ Unknown"
    if node['is_local']: return "🟢 Online (Local)"
    try:
        r = requests.get(f"{node['url']}/api/ping", params={'api_key': node['api_key']}, timeout=5)
        return "🟢 Online" if r.status_code == 200 else "🔴 Offline"
    except Exception:
        return "🔴 Offline"

@bot.command(name='vps-list')
@is_admin()
async def vps_list(ctx, node_id: int = 1):
    node = get_node(node_id)
    if not node:
        await ctx.send(embed=create_error_embed("Node Not Found", f"ID {node_id}")); return
    status = await get_node_status(node_id); online = status.startswith("🟢")
    stats = await get_host_stats(node_id)
    cpu, ram, disk = stats.get('cpu', 0.0), stats.get('ram', 0.0), stats.get('disk', 'Unknown')
    if online:
        res = f"**CPU** {cpu:.0f}% {'█'*int(cpu/5)+'░'*(20-int(cpu/5))}\n**RAM** {ram:.0f}% {'█'*int(ram/5)+'░'*(20-int(ram/5))}\n**Disk** {disk}"
    else:
        res = "⚠️ Resources unavailable"
    cur_c = get_current_vps_count(node_id); total_c = node['total_vps']
    cap = f"{cur_c}/{total_c} ({cur_c/total_c*100:.0f}%)" if total_c else "0/0 (0%)"
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM vps WHERE node_id = ?', (node_id,)); rows = cur.fetchall(); conn.close()
    running = stopped = suspended = other = 0; info = []
    for i, row in enumerate(rows, 1):
        v = dict(row)
        try:
            u = await bot.fetch_user(int(v['user_id'])); uname = u.name
        except: uname = f"Unknown ({v['user_id']})"
        st = v.get('status','unknown'); susp = v.get('suspended', False)
        if susp: suspended += 1
        elif st == 'running': running += 1
        elif st == 'stopped': stopped += 1
        else: other += 1
        em = "🟢" if st=='running' and not susp else "🟡" if susp else "🔴"
        stt = st.upper() + (" (SUSPENDED)" if susp else "") + (" (WHITELISTED)" if v.get('whitelisted', False) else "")
        info.append(f"{em} **{i}.** {uname} • `{v['container_name']}`\n _{stt} | {v.get('config','Custom')}_")
    e = create_embed(f"🖥️ VPS Dashboard - {node['name']}",
                     f"**ID:** `{node_id}` | **Region:** {node['location']}\n*Updated: <t:{int(datetime.now().timestamp())}:R>*",
                     0x10b981 if online else 0xef4444)
    add_field(e, "📡 Status", status, True); add_field(e, "🗄️ Capacity", cap, True)
    add_field(e, "📊 Resources", res)
    add_field(e, "📈 Summary", f"**Total:** {len(rows)}\n**Running:** {running} 🟢\n**Stopped:** {stopped} ⏸️\n**Suspended:** {suspended} 🟡" + (f"\n**Other:** {other} ⚠️" if other else ""), True)
    if info:
        chunks = [info[i:i+6] for i in range(0, len(info), 6)]
        add_field(e, f"📋 Active VPS (1/{len(chunks)})", "```" + "\n".join(chunks[0]) + "```")
        for idx, ch in enumerate(chunks[1:], 2):
            pe = create_embed(f"🖥️ VPS Dashboard - {node['name']} (Page {idx}/{len(chunks)})",
                              f"**ID:** `{node_id}` | **Region:** {node['location']}",
                              0x10b981 if online else 0xef4444)
            add_field(pe, "📋 VPS List", "```" + "\n".join(ch) + "```")
            await ctx.send(embed=pe)
    else:
        add_field(e, "📋 VPS List", "No deployments yet.")
    await ctx.send(embed=e)

@bot.command(name='list-all')
@is_admin()
async def list_all_vps(ctx):
    total_vps = total_users = running = stopped = suspended = whitelisted = 0
    users_sum = []; vps_info = []
    for uid, vl in vps_data.items():
        try:
            u = await bot.fetch_user(int(uid)); uc = len(vl)
            ur = sum(1 for v in vl if v.get('status')=='running' and not v.get('suspended',False))
            us = sum(1 for v in vl if v.get('status')=='stopped')
            usp = sum(1 for v in vl if v.get('suspended',False))
            uw = sum(1 for v in vl if v.get('whitelisted',False))
            total_vps += uc; running += ur; stopped += us; suspended += usp; whitelisted += uw
            total_users += 1
            users_sum.append(f"**{u.name}** ({u.mention}) - {uc} VPS ({ur} running, {usp} susp, {uw} white)")
            for i, v in enumerate(vl):
                nd = get_node(v['node_id']); nn = nd['name'] if nd else "Unknown"
                em = "🟢" if v.get('status')=='running' and not v.get('suspended',False) else "🟡" if v.get('suspended',False) else "🔴"
                stt = v.get('status','unknown').upper() + (" (SUSPENDED)" if v.get('suspended',False) else "") + (" (WHITELISTED)" if v.get('whitelisted',False) else "")
                vps_info.append(f"{em} **{u.name}** - VPS {i+1}: `{v['container_name']}` - {v.get('config','Custom')} - {stt} (Node: {nn})")
        except discord.NotFound:
            vps_info.append(f"❓ Unknown User ({uid}) - {len(vl)} VPS")
    e = create_embed("All VPS Information", "Complete overview", 0x1a1a1a)
    add_field(e, "System Overview", f"**Users:** {total_users}\n**VPS:** {total_vps}\n**Running:** {running}\n**Stopped:** {stopped}\n**Suspended:** {suspended}\n**Whitelisted:** {whitelisted}")
    await ctx.send(embed=e)
    if users_sum:
        t = "\n".join(users_sum); e2 = create_embed("User Summary", "All users", 0x1a1a1a)
        for idx, ch in enumerate([t[i:i+1024] for i in range(0, len(t), 1024)], 1):
            add_field(e2, f"Users (Part {idx})", ch)
        await ctx.send(embed=e2)
    if vps_info:
        t = "\n".join(vps_info)
        for idx, ch in enumerate([t[i:i+1024] for i in range(0, len(t), 1024)], 1):
            e3 = create_embed(f"VPS Details (Part {idx})", "All deployments", 0x1a1a1a)
            add_field(e3, "VPS List", ch); await ctx.send(embed=e3)

@bot.command(name='manage-shared')
async def manage_shared_vps(ctx, owner: discord.Member, vps_number: int):
    oid = str(owner.id); uid = str(ctx.author.id)
    if oid not in vps_data or vps_number < 1 or vps_number > len(vps_data[oid]):
        await ctx.send(embed=create_error_embed("Invalid VPS", "Invalid VPS.")); return
    v = vps_data[oid][vps_number-1]
    if uid not in v.get("shared_with", []):
        await ctx.send(embed=create_error_embed("Access Denied", "No access.")); return
    view = ManageView(uid, [v], is_shared=True, owner_id=oid, actual_index=vps_number-1)
    await ctx.send(embed=await view.get_initial_embed(), view=view)

@bot.command(name='share-user')
async def share_user(ctx, shared_user: discord.Member, vps_number: int):
    uid = str(ctx.author.id); sid = str(shared_user.id)
    if uid not in vps_data or vps_number < 1 or vps_number > len(vps_data[uid]):
        await ctx.send(embed=create_error_embed("Invalid VPS", "Invalid VPS.")); return
    v = vps_data[uid][vps_number-1]; v.setdefault("shared_with", [])
    if sid in v["shared_with"]:
        await ctx.send(embed=create_error_embed("Already Shared", f"{shared_user.mention} already has access!")); return
    v["shared_with"].append(sid); save_vps_data()
    await ctx.send(embed=create_success_embed("VPS Shared", f"VPS #{vps_number} shared with {shared_user.mention}!"))
    try:
        await shared_user.send(embed=create_embed("VPS Access Granted", f"You have access to VPS #{vps_number} from {ctx.author.mention}.", 0x00ff88))
    except discord.Forbidden: pass

@bot.command(name='share-ruser')
async def revoke_share(ctx, shared_user: discord.Member, vps_number: int):
    uid = str(ctx.author.id); sid = str(shared_user.id)
    if uid not in vps_data or vps_number < 1 or vps_number > len(vps_data[uid]):
        await ctx.send(embed=create_error_embed("Invalid VPS", "Invalid VPS.")); return
    v = vps_data[uid][vps_number-1]; v.setdefault("shared_with", [])
    if sid not in v["shared_with"]:
        await ctx.send(embed=create_error_embed("Not Shared", f"{shared_user.mention} has no access!")); return
    v["shared_with"].remove(sid); save_vps_data()
    await ctx.send(embed=create_success_embed("Access Revoked", f"Access revoked from {shared_user.mention}!"))
    try:
        await shared_user.send(embed=create_embed("VPS Access Revoked", f"Access to VPS #{vps_number} revoked.", 0xff3366))
    except discord.Forbidden: pass

@bot.command(name='ports-add-user')
@is_admin()
async def ports_add_user(ctx, amount: int, user: discord.Member):
    if amount <= 0:
        await ctx.send(embed=create_error_embed("Invalid Amount", "Must be positive.")); return
    allocate_ports(str(user.id), amount)
    e = create_success_embed("Ports Allocated", f"Allocated {amount} to {user.mention}.")
    add_field(e, "Quota", f"Total: {get_user_allocation(str(user.id))}"); await ctx.send(embed=e)

@bot.command(name='ports-remove-user')
@is_admin()
async def ports_remove_user(ctx, amount: int, user: discord.Member):
    if amount <= 0:
        await ctx.send(embed=create_error_embed("Invalid Amount", "Must be positive.")); return
    cur_a = get_user_allocation(str(user.id))
    if amount > cur_a: amount = cur_a
    deallocate_ports(str(user.id), amount)
    e = create_success_embed("Ports Deallocated", f"Removed {amount} from {user.mention}.")
    add_field(e, "Remaining", f"{get_user_allocation(str(user.id))}"); await ctx.send(embed=e)

@bot.command(name='ports-revoke')
@is_admin()
async def ports_revoke(ctx, forward_id: int):
    ok, uid = await remove_port_forward(forward_id, is_admin=True)
    if ok and uid:
        await ctx.send(embed=create_success_embed("Revoked", f"Port forward ID {forward_id} revoked."))
    else:
        await ctx.send(embed=create_error_embed("Failed", "Not found or failed."))

@bot.command(name='ports')
async def ports_command(ctx, subcmd: str = None, *args):
    uid = str(ctx.author.id)
    allocated = get_user_allocation(uid); used = get_user_used_ports(uid); avail = allocated - used
    if subcmd is None:
        e = create_info_embed("Port Forwarding Help", f"**Quota:** Allocated: {allocated}, Used: {used}, Available: {avail}")
        add_field(e, "Commands", f"{PREFIX}ports add <vps_num> <port>\n{PREFIX}ports list\n{PREFIX}ports remove <id>")
        await ctx.send(embed=e); return
    if subcmd == 'add':
        if len(args) < 2: await ctx.send(embed=create_error_embed("Usage", f"{PREFIX}ports add <vps_number> <port>")); return
        try:
            vn, vp = int(args[0]), int(args[1])
            if vp < 1 or vp > 65535: raise ValueError
        except ValueError:
            await ctx.send(embed=create_error_embed("Invalid Input", "Invalid numbers.")); return
        vl = vps_data.get(uid, [])
        if vn < 1 or vn > len(vl):
            await ctx.send(embed=create_error_embed("Invalid VPS", "Invalid VPS.")); return
        v = vl[vn-1]
        if used >= allocated:
            await ctx.send(embed=create_error_embed("Quota Exceeded", f"Allocated: {allocated}, Used: {used}.")); return
        hp = await create_port_forward(uid, v['container_name'], vp, v['node_id'])
        if hp:
            e = create_success_embed("Port Forward Created", f"VPS #{vn} port {vp} → host {hp}.")
            add_field(e, "Access", f"{get_public_ip()}:{hp} → VPS:{vp} (TCP & UDP)")
            add_field(e, "Quota", f"Used: {used+1}/{allocated}"); await ctx.send(embed=e)
        else:
            await ctx.send(embed=create_error_embed("Failed", "Could not assign port."))
    elif subcmd == 'list':
        fw = get_user_forwards(uid)
        e = create_info_embed("Your Port Forwards", f"**Quota:** Allocated: {allocated}, Used: {used}, Available: {avail}")
        if not fw: add_field(e, "Forwards", "No active forwards.")
        else:
            txt = []
            for f in fw:
                vn = next((i+1 for i, v in enumerate(vps_data.get(uid, [])) if v['container_name'] == f['vps_container']), 'Unknown')
                cr = datetime.fromisoformat(f['created_at']).strftime('%Y-%m-%d %H:%M')
                txt.append(f"**ID {f['id']}** - VPS #{vn}: {f['vps_port']} → {f['host_port']} ({cr})")
            add_field(e, "Active", "\n".join(txt[:10]))
            if len(fw) > 10: add_field(e, "Note", f"Showing 10 of {len(fw)}.")
        await ctx.send(embed=e)
    elif subcmd == 'remove':
        if len(args) < 1: await ctx.send(embed=create_error_embed("Usage", f"{PREFIX}ports remove <id>")); return
        try: fid = int(args[0])
        except ValueError: await ctx.send(embed=create_error_embed("Invalid ID", "Must be int.")); return
        ok, _ = await remove_port_forward(fid)
        if ok:
            e = create_success_embed("Removed", f"Port forward {fid} removed.")
            add_field(e, "Quota", f"Used: {used-1}/{allocated}"); await ctx.send(embed=e)
        else:
            await ctx.send(embed=create_error_embed("Not Found", "ID not found."))
    else:
        await ctx.send(embed=create_error_embed("Invalid", "Use: add/list/remove"))

@bot.command(name='delete-vps')
@is_admin()
async def delete_vps(ctx, user: discord.Member, vps_number: int, *, reason: str = "No reason"):
    uid = str(user.id)
    if uid not in vps_data or vps_number < 1 or vps_number > len(vps_data[uid]):
        await ctx.send(embed=create_error_embed("Invalid VPS", "Invalid VPS.")); return
    v = vps_data[uid][vps_number-1]; cname = v["container_name"]; nid = v.get("node_id", 1)
    await ctx.send(embed=create_info_embed("Deleting VPS", f"Removing VPS #{vps_number}..."))
    node_result = "Not checked"
    try:
        await execute_lxc(cname, f"delete {cname} --force", node_id=nid)
        node_result = "Deleted successfully."
    except Exception as e:
        err = str(e).lower()
        node_result = "Container not found (DB cleanup)." if any(x in err for x in ["not found", "no such"]) else f"Failed: {e}"
    conn = get_db(); cur = conn.cursor()
    cur.execute("DELETE FROM vps WHERE container_name = ?", (cname,))
    cur.execute("DELETE FROM port_forwards WHERE vps_container = ?", (cname,))
    conn.commit(); conn.close()
    del vps_data[uid][vps_number-1]
    if not vps_data[uid]:
        del vps_data[uid]
        if ctx.guild:
            r = await get_or_create_vps_role(ctx.guild)
            if r and r in user.roles:
                try: await user.remove_roles(r, reason="No VPS")
                except discord.Forbidden: pass
    save_vps_data()
    e = create_success_embed(f"🌟 {BOT_NAME} - VPS Deleted Successfully")
    add_field(e, "Owner", user.mention, True); add_field(e, "VPS Number", f"#{vps_number}", True)
    add_field(e, "Container", cname); add_field(e, "Node Result", node_result); add_field(e, "Reason", reason)
    await ctx.send(embed=e)

@bot.command(name='add-resources')
@is_admin()
async def add_resources(ctx, vps_id: str, ram: int = None, cpu: int = None, disk: int = None):
    if ram is None and cpu is None and disk is None:
        await ctx.send(embed=create_error_embed("Missing Parameters", "Specify ram, cpu, or disk.")); return
    found = None; uid = None; idx = None
    for u, vl in vps_data.items():
        for i, v in enumerate(vl):
            if v['container_name'] == vps_id: found, uid, idx = v, u, i; break
        if found: break
    if not found:
        await ctx.send(embed=create_error_embed("VPS Not Found", f"No VPS: `{vps_id}`")); return
    nid = found['node_id']; was_running = found.get('status')=='running' and not found.get('suspended',False)
    if was_running:
        await ctx.send(embed=create_info_embed("Stopping VPS", f"Stopping `{vps_id}`..."))
        try:
            await execute_lxc(vps_id, f"stop {vps_id}", node_id=nid)
            found['status'] = 'stopped'; save_vps_data()
        except Exception as e:
            await ctx.send(embed=create_error_embed("Stop Failed", str(e))); return
    changes = []
    try:
        cr = int(found['ram'].replace('GB','')); cc = int(found['cpu']); cd = int(found['storage'].replace('GB',''))
        nr, nc, nd = cr, cc, cd
        if ram and ram > 0:
            nr += ram; await execute_lxc(vps_id, f"config set {vps_id} limits.memory {nr*1024}MB", node_id=nid)
            changes.append(f"RAM: +{ram}GB (total {nr}GB)")
        if cpu and cpu > 0:
            nc += cpu; await execute_lxc(vps_id, f"config set {vps_id} limits.cpu {nc}", node_id=nid)
            changes.append(f"CPU: +{cpu} (total {nc})")
        if disk and disk > 0:
            nd += disk; await execute_lxc(vps_id, f"config device set {vps_id} root size={nd}GB", node_id=nid)
            changes.append(f"Disk: +{disk}GB (total {nd}GB)")
        found['ram'] = f"{nr}GB"; found['cpu'] = str(nc); found['storage'] = f"{nd}GB"
        found['config'] = f"{nr}GB RAM / {nc} CPU / {nd}GB Disk"
        vps_data[uid][idx] = found; save_vps_data()
        if was_running:
            await execute_lxc(vps_id, f"start {vps_id}", node_id=nid)
            found['status'] = 'running'; save_vps_data()
            await apply_internal_permissions(vps_id, nid)
            await recreate_port_forwards(vps_id)
        e = create_success_embed("Resources Added", f"Added to `{vps_id}`")
        add_field(e, "Changes", "\n".join(changes))
        if disk: add_field(e, "Disk Note", "Run `sudo resize2fs /` inside VPS.")
        await ctx.send(embed=e)
    except Exception as e:
        await ctx.send(embed=create_error_embed("Failed", str(e)))

@bot.command(name='status')
@is_admin()
async def system_status(ctx):
    start_time = time.time()
    nodes = get_nodes(); total_nodes = len(nodes)
    running_nodes = stopped_nodes = local_nodes = remote_nodes = 0
    total_vps = total_users = running_vps = stopped_vps = suspended_vps = whitelisted_vps = 0
    total_admins = len(admin_data.get("admins", [])) + len(main_admin_ids)
    conn = get_db(); cur = conn.cursor()
    cur.execute("SELECT SUM(allocated_ports) FROM port_allocations"); tpa = cur.fetchone()[0] or 0
    cur.execute("SELECT COUNT(*) FROM port_forwards"); tpu = cur.fetchone()[0] or 0
    conn.close()
    tra = tca = tda = 0
    for uid, vl in vps_data.items():
        total_vps += len(vl)
        for v in vl:
            if v.get('suspended', False): suspended_vps += 1
            elif v.get('status') == 'running': running_vps += 1
            else: stopped_vps += 1
            if v.get('whitelisted', False): whitelisted_vps += 1
            try: tra += int(v['ram'].replace('GB',''))
            except: pass
            try: tca += int(v['cpu'])
            except: pass
            try: tda += int(v['storage'].replace('GB',''))
            except: pass
    total_users = len(vps_data)
    ns = []
    for n in nodes:
        if n['is_local']: local_nodes += 1; nt = "🖥️ Local"
        else: remote_nodes += 1; nt = "🌐 Remote"
        if n['is_local']:
            st = "🟢 Online"; running_nodes += 1
        else:
            try:
                r = requests.get(f"{n['url']}/api/ping", params={'api_key': n['api_key']}, timeout=5)
                st = "🟢 Online" if r.status_code == 200 else "🔴 Offline"
                if r.status_code == 200: running_nodes += 1
                else: stopped_nodes += 1
            except:
                st = "🔴 Offline"; stopped_nodes += 1
        nc = get_current_vps_count(n['id']); cap = n['total_vps']
        up = (nc/cap*100) if cap else 0
        ns.append(f"**{n['name']}** ({nt})\n📍 {n['location']} • 📊 {nc}/{cap} VPS ({up:.0f}%)\nStatus: {st}")
    rt = (time.time() - start_time) * 1000
    e = create_embed("📊 System Status Dashboard", f"**{BOT_NAME}** - Complete overview\n*Generated in {rt:.0f}ms*")
    add_field(e, "🤖 Bot Status",
              f"**Latency:** {round(bot.latency*1000)}ms\n**Version:** {BOT_VERSION}\n**Developer:** {BOT_DEVELOPER}", True)
    main_admin_lines = []
    for idx, mid in enumerate(sorted(main_admin_ids), 1):
        try:
            mu = await bot.fetch_user(int(mid))
            main_admin_lines.append(f"**{idx}.** {mu.mention} (`{mid}`)")
        except Exception:
            main_admin_lines.append(f"**{idx}.** <@{mid}> (`{mid}`)")
    add_field(e, "👑 Main Admins", "\n".join(main_admin_lines) if main_admin_lines else "None", False)
    admin_lines = []
    for aid in admin_data.get("admins", []):
        try:
            au = await bot.fetch_user(int(aid))
            admin_lines.append(f"• {au.mention}")
        except Exception:
            admin_lines.append(f"• <@{aid}>")
    add_field(e, "🛡️ Regular Admins", "\n".join(admin_lines) if admin_lines else "None", True)
    add_field(e, "🌐 Nodes",
              f"**Total:** {total_nodes}\n**Running:** {running_nodes} 🟢\n**Stopped:** {stopped_nodes} 🔴\n**Local/Remote:** {local_nodes}/{remote_nodes}", True)
    add_field(e, "👥 Users & VPS",
              f"**Users:** {total_users}\n**VPS:** {total_vps}\n**Running:** {running_vps} 🟢\n**Stopped:** {stopped_vps} 🔴\n**Suspended:** {suspended_vps} 🟡\n**Whitelisted:** {whitelisted_vps} ✅", True)
    add_field(e, "💾 Allocated", f"**RAM:** {tra} GB\n**CPU:** {tca} Cores\n**Disk:** {tda} GB", True)
    add_field(e, "⚙️ System", f"**Admins:** {total_admins}\n**Ports Alloc:** {tpa}\n**Ports Used:** {tpu}", True)
    if ns:
        t = "\n\n".join(ns)
        for idx, ch in enumerate([t[i:i+1024] for i in range(0, len(t), 1024)], 1):
            add_field(e, "📡 Node Details" if idx == 1 else f"📡 Node Details (Part {idx})", ch)
    health = "✅ Excellent"
    if running_nodes == 0: health = "🔴 Critical"
    elif stopped_nodes > 0: health = "🟡 Warning"
    add_field(e, "🏥 Health", health)
    await ctx.send(embed=e)

@bot.command(name='status-summary')
@is_admin()
async def status_summary(ctx):
    nodes = get_nodes(); rn = 0
    for n in nodes:
        if n['is_local']: rn += 1
        else:
            try:
                if requests.get(f"{n['url']}/api/ping", params={'api_key': n['api_key']}, timeout=3).status_code == 200: rn += 1
            except: pass
    tv = sum(len(vl) for vl in vps_data.values()); tu = len(vps_data)
    rv = sv = susp = 0
    for vl in vps_data.values():
        for v in vl:
            if v.get('suspended', False): susp += 1
            elif v.get('status') == 'running': rv += 1
            else: sv += 1
    main_list = ", ".join(f"<@{mid}>" for mid in sorted(main_admin_ids))
    e = create_success_embed("📈 Quick Status Summary",
        f"**Nodes:** {rn}/{len(nodes)} 🟢\n**VPS:** {tv}\n• Running: {rv} 🟢\n• Stopped: {sv} 🔴\n• Suspended: {susp} 🟡\n**Users:** {tu}\n**Main Admins:** {main_list}\n**Latency:** {round(bot.latency*1000)}ms")
    await ctx.send(embed=e)

@bot.command(name='admin-add')
@is_main_admin()
async def admin_add(ctx, user: discord.Member):
    uid = str(user.id)
    if uid in main_admin_ids: await ctx.send(embed=create_error_embed("Already Admin", "Main admin already!")); return
    if uid in admin_data.get("admins", []): await ctx.send(embed=create_error_embed("Already Admin", f"{user.mention} is admin!")); return
    admin_data["admins"].append(uid); save_admin_data()
    await ctx.send(embed=create_success_embed("Admin Added", f"{user.mention} is now admin!"))

@bot.command(name='admin-remove')
@is_main_admin()
async def admin_remove(ctx, user: discord.Member):
    uid = str(user.id)
    if uid in main_admin_ids: await ctx.send(embed=create_error_embed("Cannot Remove", "Main admin!")); return
    if uid not in admin_data.get("admins", []): await ctx.send(embed=create_error_embed("Not Admin", f"{user.mention} isn't admin!")); return
    admin_data["admins"].remove(uid); save_admin_data()
    await ctx.send(embed=create_success_embed("Admin Removed", f"{user.mention} no longer admin!"))

@bot.command(name='add-admin')
@is_main_admin()
async def add_admin_id(ctx, user_id: str):
    if user_id in main_admin_ids:
        await ctx.send(embed=create_error_embed("Already Main Admin", "ID already in main admins.")); return
    main_admin_ids.add(user_id); save_main_admins()
    await ctx.send(embed=create_success_embed("Main Admin Added", f"<@{user_id}> added as main admin."))

# ===================== NOVANODES EXTRAS: INACTIVITY CLEANUP + RELOCATE =====================
#  1) Inactivity confirmation: DM with a "keep my VPS" button. Ignored => VPS stopped, then deleted after a grace period.
#  2) Relocate: adopt VPS containers created by other LXC/LXD bots (SVM, EVM, ...) with one click.
# ============================================================================================

INACTIVITY_LOG_CHANNEL_ID = os.getenv('INACTIVITY_LOG_CHANNEL_ID', '').strip()
INACTIVITY_SAMPLE_MINUTES = 30
INACTIVITY_MAX_NOTICES_PER_PASS = 10
_INACT_LOCK = None
_extras_started = False


def _inact_lock() -> asyncio.Lock:
    global _INACT_LOCK
    if _INACT_LOCK is None:
        _INACT_LOCK = asyncio.Lock()
    return _INACT_LOCK


def _uid_from_arg(arg: Optional[str]) -> Optional[str]:
    m = re.search(r'\d{15,20}', arg or '')
    return m.group(0) if m else None


def _is_bot_admin(uid: str) -> bool:
    return str(uid) in main_admin_ids or str(uid) in admin_data.get('admins', [])


def _find_vps(uid: str, container_name: str) -> Optional[Dict[str, Any]]:
    for v in vps_data.get(str(uid), []):
        if v['container_name'] == container_name:
            return v
    return None


def _ts(dt: datetime) -> str:
    return f"<t:{int(dt.timestamp())}:R>"


def _fmt_time(dt: datetime) -> str:
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def _iso(x) -> Optional[str]:
    return x.isoformat() if isinstance(x, datetime) else x


def inactivity_cfg() -> Dict[str, Any]:
    def _num(key, env, default, cast=int):
        try:
            return cast(get_setting(key, os.getenv(env, default)))
        except (TypeError, ValueError):
            return cast(default)
    enabled = str(get_setting('inactivity_enabled', os.getenv('INACTIVITY_ENABLED', 'false'))).strip().lower()
    return {
        'enabled': enabled in ('1', 'true', 'yes', 'on'),
        'days': max(1, _num('inactivity_days', 'INACTIVITY_DAYS', '7')),
        'hours': max(1, _num('inactivity_hours', 'INACTIVITY_CONFIRM_HOURS', '12')),
        'grace': max(0, _num('inactivity_grace', 'INACTIVITY_GRACE_HOURS', '24')),
        'cpu': max(0.0, _num('inactivity_cpu', 'INACTIVITY_MIN_CPU_PCT', '1.0', float)),
    }


# ---------------------------------------------------------------- activity tracking
def touch_activity(container_name: str):
    """Mark a VPS as 'used just now' (owner interacted with it)."""
    now = datetime.now().isoformat()
    try:
        conn = get_db(); cur = conn.cursor()
        cur.execute('''INSERT INTO vps_activity (container_name, last_active, window_start, window_cpu, last_cpu, last_sample)
                       VALUES (?, ?, ?, 0, 0, NULL)
                       ON CONFLICT(container_name) DO UPDATE SET last_active = excluded.last_active''',
                    (container_name, now, now))
        conn.commit(); conn.close()
    except Exception as e:
        logger.warning(f"touch_activity({container_name}) failed: {e}")


def touch_user_activity(user_id: str):
    for v in vps_data.get(str(user_id), []):
        touch_activity(v['container_name'])


def get_activity(container_name: str) -> Optional[Dict[str, Any]]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM vps_activity WHERE container_name = ?', (container_name,))
    row = cur.fetchone(); conn.close()
    return dict(row) if row else None


def apply_usage_sample(container_name: str, cpu_seconds: float, now: datetime, min_cpu_pct: float):
    """Feed one CPU sample. Every 24h window with avg CPU >= min_cpu_pct counts as 'in use'."""
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM vps_activity WHERE container_name = ?', (container_name,))
    row = cur.fetchone()
    stamp = now.isoformat()
    if row is None:
        cur.execute('INSERT INTO vps_activity (container_name, last_active, window_start, window_cpu, last_cpu, last_sample) VALUES (?, ?, ?, 0, ?, ?)',
                    (container_name, stamp, stamp, cpu_seconds, stamp))
    elif row['last_sample'] is None:
        cur.execute('UPDATE vps_activity SET last_cpu = ?, last_sample = ? WHERE container_name = ?', (cpu_seconds, stamp, container_name))
    else:
        last_active = row['last_active']
        window_start = datetime.fromisoformat(row['window_start'])
        window_cpu = float(row['window_cpu'] or 0.0)
        last_cpu = float(row['last_cpu'] or 0.0)
        delta = cpu_seconds - last_cpu if cpu_seconds >= last_cpu else cpu_seconds  # counter reset => container restarted
        window_cpu += max(0.0, delta)
        elapsed = (now - window_start).total_seconds()
        if elapsed >= 86400:
            if window_cpu / elapsed * 100.0 >= min_cpu_pct:
                last_active = stamp
            window_start, window_cpu = now, 0.0
        cur.execute('UPDATE vps_activity SET last_active = ?, window_start = ?, window_cpu = ?, last_cpu = ?, last_sample = ? WHERE container_name = ?',
                    (last_active, window_start.isoformat(), window_cpu, cpu_seconds, stamp, container_name))
    conn.commit(); conn.close()


async def sample_node_usage(node_id: int) -> Dict[str, Dict[str, Any]]:
    out = await execute_lxc("", "list --format json", timeout=90, node_id=node_id)
    items = json.loads(out) if isinstance(out, str) and out.strip() else []
    usage = {}
    for inst in items:
        if inst.get('type', 'container') != 'container' or not inst.get('name'):
            continue
        state = inst.get('state') or {}
        cpu_ns = (state.get('cpu') or {}).get('usage') or 0
        usage[inst['name']] = {'status': (inst.get('status') or '').lower(), 'cpu_s': float(cpu_ns) / 1e9}
    return usage


# ---------------------------------------------------------------- notices (DB)
def get_notice(uid: str) -> Optional[Dict[str, Any]]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT * FROM inactivity_notices WHERE user_id = ?', (str(uid),))
    row = cur.fetchone(); conn.close()
    if not row:
        return None
    n = dict(row); n['containers'] = json.loads(n.get('containers') or '[]')
    return n


def get_all_notices() -> List[Dict[str, Any]]:
    conn = get_db(); cur = conn.cursor()
    cur.execute('SELECT user_id FROM inactivity_notices ORDER BY deadline')
    ids = [r[0] for r in cur.fetchall()]; conn.close()
    return [n for n in (get_notice(i) for i in ids) if n]


def save_notice(uid: str, status: str, sent_at, deadline, delete_at, containers: List[Dict[str, Any]],
                channel_id: Optional[str] = None, message_id: Optional[str] = None):
    conn = get_db(); cur = conn.cursor()
    cur.execute('''INSERT OR REPLACE INTO inactivity_notices (user_id, status, sent_at, deadline, delete_at, containers, channel_id, message_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                (str(uid), status, _iso(sent_at), _iso(deadline), _iso(delete_at), json.dumps(containers), channel_id, message_id))
    conn.commit(); conn.close()


def delete_notice(uid: str):
    conn = get_db(); cur = conn.cursor()
    cur.execute('DELETE FROM inactivity_notices WHERE user_id = ?', (str(uid),))
    conn.commit(); conn.close()


def _has_scheduled_notice(uid: str) -> bool:
    n = get_notice(uid)
    return bool(n and n['status'] == 'scheduled')


def _recent_dm_fail(uid: str) -> bool:
    raw = get_setting(f'inactivity_dmfail_{uid}')
    try:
        return bool(raw) and (datetime.now() - datetime.fromisoformat(raw)).total_seconds() < 86400
    except ValueError:
        return False


# ---------------------------------------------------------------- embeds
def _footer(e: discord.Embed, tail: str = "Inactive VPS cleanup") -> discord.Embed:
    e.set_footer(text=f"{BOT_NAME} v{BOT_VERSION} • {tail} • Made by {BOT_DEVELOPER}", icon_url=BRAND_ICON_URL)
    return e


def inactivity_embed(deadline: datetime, hours: int) -> discord.Embed:
    unit = "hour" if hours == 1 else "hours"
    e = discord.Embed(
        title="⚠️ VPS Inactivity Confirmation",
        description=("We're checking which VPS instances are still in use.\n\n"
                     f"Click the button below within **{hours} {unit}** to keep all your VPS instances. "
                     "If you don't confirm before the deadline, **all VPS instances registered to your account will be scheduled for deletion.**"),
        color=0xFFA500)
    e.add_field(name="⏳ Deadline", value=f"`{_fmt_time(deadline)}` (server time) • {_ts(deadline)}", inline=False)
    return _footer(e)


def inactivity_scheduled_embed(delete_at: datetime) -> discord.Embed:
    e = discord.Embed(
        title="🗑️ VPS Scheduled for Deletion",
        description=("You didn't confirm in time, so your VPS instances were **stopped** and are now **scheduled for deletion**.\n\n"
                     "Click the button below before the deletion time to cancel it and bring your VPS back."),
        color=0xFF3366)
    e.add_field(name="🗓️ Deletion time", value=f"`{_fmt_time(delete_at)}` (server time) • {_ts(delete_at)}", inline=False)
    return _footer(e)


def inactivity_confirmed_embed(restored: List[str]) -> discord.Embed:
    desc = "Thanks! Your VPS instances are safe and the cleanup has been cancelled."
    if restored:
        names = ", ".join("`" + c + "`" for c in restored)
        desc += "\n\nRestarted: " + names
    return _footer(discord.Embed(title="✅ VPS Confirmed", description=desc, color=0x00FF88))


def inactivity_closed_embed(reason: str) -> discord.Embed:
    return _footer(discord.Embed(title="ℹ️ VPS Inactivity Confirmation", description=reason, color=0x808080))


def inactivity_deleted_embed(deleted: List[str]) -> discord.Embed:
    names = "\n".join("• `" + c + "`" for c in deleted)
    return _footer(discord.Embed(title="🗑️ VPS Deleted",
                                 description="These VPS instances were deleted because they were not confirmed in time:\n" + names,
                                 color=0xFF3366))


class InactivityConfirmView(discord.ui.View):
    """Persistent view: one static custom_id, the clicker (DM recipient) identifies the notice."""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="✅ Keep my VPS", style=discord.ButtonStyle.success, custom_id="nova:inactivity_confirm")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        ok, restored, _ = await confirm_inactivity(str(interaction.user.id))
        if ok:
            embed = inactivity_confirmed_embed(restored)
        else:
            embed = inactivity_closed_embed("This confirmation is no longer active (already confirmed, cancelled or expired).")
        try:
            await interaction.edit_original_response(embed=embed, view=None)
        except Exception as e:
            logger.warning(f"Inactivity: couldn't update confirm message: {e}")


# ---------------------------------------------------------------- core logic
async def _inactivity_log(text: str):
    logger.info(f"[inactivity] {text}")
    if not INACTIVITY_LOG_CHANNEL_ID.isdigit():
        return
    try:
        ch = bot.get_channel(int(INACTIVITY_LOG_CHANNEL_ID)) or await bot.fetch_channel(int(INACTIVITY_LOG_CHANNEL_ID))
        await ch.send(embed=create_info_embed("🧹 Inactivity Cleanup", text))
    except Exception as e:
        logger.warning(f"Inactivity log channel send failed: {e}")


async def _edit_notice_message(n: Dict[str, Any], embed: discord.Embed, view=None):
    if not n.get('channel_id') or not n.get('message_id'):
        return
    try:
        ch = bot.get_channel(int(n['channel_id'])) or await bot.fetch_channel(int(n['channel_id']))
        msg = await ch.fetch_message(int(n['message_id']))
        await msg.edit(embed=embed, view=view)
    except Exception as e:
        logger.warning(f"Inactivity: couldn't edit notice message: {e}")


async def _remove_vps_role(uid: str):
    if not VPS_USER_ROLE_ID:
        return
    for g in bot.guilds:
        m, role = g.get_member(int(uid)), g.get_role(VPS_USER_ROLE_ID)
        if m and role and role in m.roles:
            try:
                await m.remove_roles(role, reason="No VPS left (inactivity cleanup)")
            except Exception:
                pass


async def _delete_vps_record(uid: str, v: Dict[str, Any]) -> tuple[bool, str]:
    cname, nid = v['container_name'], v.get('node_id', 1)
    try:
        await execute_lxc(cname, f"delete {cname} --force", node_id=nid)
        detail = "deleted"
    except Exception as e:
        if any(x in str(e).lower() for x in ("not found", "no such")):
            detail = "container already gone"
        else:
            return False, f"failed: {e}"
    conn = get_db(); cur = conn.cursor()
    cur.execute("DELETE FROM vps WHERE container_name = ?", (cname,))
    cur.execute("DELETE FROM port_forwards WHERE vps_container = ?", (cname,))
    cur.execute("DELETE FROM vps_activity WHERE container_name = ?", (cname,))
    conn.commit(); conn.close()
    remaining = [x for x in vps_data.get(uid, []) if x['container_name'] != cname]
    if remaining:
        vps_data[uid] = remaining
    else:
        vps_data.pop(uid, None)
        await _remove_vps_role(uid)
    return True, detail


async def confirm_inactivity(uid: str, by_admin: bool = False):
    """User pressed the button (or an admin cancelled). Returns (ok, restarted_containers, notice)."""
    async with _inact_lock():
        n = get_notice(uid)
        if not n or n['status'] not in ('pending', 'scheduled'):
            return False, [], None
        restored = []
        for c in n['containers']:
            v = _find_vps(uid, c['name'])
            if not v:
                continue
            touch_activity(c['name'])
            if n['status'] == 'scheduled':
                v['suspended'] = False
                if c.get('was_running'):
                    try:
                        await safe_start_container(c['name'], v.get('node_id', 1))
                        v['status'] = 'running'
                        restored.append(c['name'])
                    except Exception as e:
                        logger.error(f"Inactivity: couldn't restart {c['name']}: {e}")
        if n['status'] == 'scheduled':
            save_vps_data()
        delete_notice(uid)
    who = "an admin cancelled the cleanup for" if by_admin else "confirmation received from"
    await _inactivity_log(f"✅ {who} <@{uid}>. Restarted: {len(restored)} VPS.")
    return True, restored, n


async def _send_notice(uid: str, vps_list: List[Dict[str, Any]], cfg: Dict[str, Any]) -> tuple[bool, str]:
    now = datetime.now()
    deadline = now + timedelta(hours=cfg['hours'])
    containers = [{'name': v['container_name'], 'was_running': v.get('status') == 'running'} for v in vps_list]
    save_notice(uid, 'pending', now, deadline, None, containers)
    try:
        user = bot.get_user(int(uid)) or await bot.fetch_user(int(uid))
        msg = await user.send(embed=inactivity_embed(deadline, cfg['hours']), view=InactivityConfirmView())
    except Exception as e:
        delete_notice(uid)
        set_setting(f'inactivity_dmfail_{uid}', now.isoformat())
        logger.warning(f"Inactivity: DM to {uid} failed: {e}")
        return False, type(e).__name__
    save_notice(uid, 'pending', now, deadline, None, containers, str(msg.channel.id), str(msg.id))
    await _inactivity_log(f"📨 Confirmation DM sent to <@{uid}> ({len(containers)} VPS). Deadline {_fmt_time(deadline)}.")
    return True, "sent"


async def _schedule_deletion(n: Dict[str, Any], cfg: Dict[str, Any]):
    uid, now = n['user_id'], datetime.now()
    for c in n['containers']:
        v = _find_vps(uid, c['name'])
        if not v or v.get('whitelisted'):
            continue
        try:
            await execute_lxc(c['name'], f"stop {c['name']}", timeout=120, node_id=v.get('node_id', 1))
            v['status'] = 'stopped'
        except Exception as e:
            if any(x in str(e).lower() for x in ('already', 'not running', 'stopped')):
                v['status'] = 'stopped'
            else:
                logger.warning(f"Inactivity: couldn't stop {c['name']}: {e}")
        v['suspended'] = True
        v.setdefault('suspension_history', []).append(
            {'time': now.isoformat(), 'reason': 'Inactivity: not confirmed before deadline', 'by': 'auto'})
    save_vps_data()
    await _edit_notice_message(n, inactivity_closed_embed("The confirmation window ended without a response."), None)
    if cfg['grace'] <= 0:
        await _run_deletion(n)
        return
    delete_at = now + timedelta(hours=cfg['grace'])
    ch_id, msg_id = n.get('channel_id'), n.get('message_id')
    try:
        user = bot.get_user(int(uid)) or await bot.fetch_user(int(uid))
        m = await user.send(embed=inactivity_scheduled_embed(delete_at), view=InactivityConfirmView())
        ch_id, msg_id = str(m.channel.id), str(m.id)
    except Exception as e:
        logger.warning(f"Inactivity: couldn't DM scheduled-deletion notice to {uid}: {e}")
    save_notice(uid, 'scheduled', n['sent_at'], n['deadline'], delete_at, n['containers'], ch_id, msg_id)
    await _inactivity_log(f"⏰ <@{uid}> did not confirm. {len(n['containers'])} VPS stopped, deletion at {_fmt_time(delete_at)}.")


async def _run_deletion(n: Dict[str, Any]):
    uid = n['user_id']
    deleted, failed = [], []
    for c in n['containers']:
        v = _find_vps(uid, c['name'])
        if not v or v.get('whitelisted'):
            continue
        ok, detail = await _delete_vps_record(uid, v)
        if ok:
            deleted.append(c['name'])
        else:
            failed.append(c['name'])
            logger.warning(f"Inactivity: delete {c['name']} {detail}")
    if failed:
        retry = datetime.now() + timedelta(hours=1)
        save_notice(uid, 'scheduled', n['sent_at'], n['deadline'], retry, n['containers'], n.get('channel_id'), n.get('message_id'))
        await _inactivity_log(f"⚠️ Deleting {len(failed)} VPS of <@{uid}> failed. Retrying at {_fmt_time(retry)}.")
    else:
        delete_notice(uid)
    if deleted:
        await _edit_notice_message(n, inactivity_closed_embed("Your VPS instances were deleted."), None)
        try:
            user = bot.get_user(int(uid)) or await bot.fetch_user(int(uid))
            await user.send(embed=inactivity_deleted_embed(deleted))
        except Exception as e:
            logger.warning(f"Inactivity: couldn't DM deletion notice to {uid}: {e}")
        await _inactivity_log(f"🗑️ Deleted {len(deleted)} VPS of <@{uid}> (inactive, not confirmed).")


async def process_inactivity_notices(cfg: Dict[str, Any]):
    now = datetime.now()
    async with _inact_lock():
        for n in get_all_notices():
            try:
                if n['status'] == 'pending' and now >= datetime.fromisoformat(n['deadline']):
                    await _schedule_deletion(n, cfg)
                elif n['status'] == 'scheduled' and n.get('delete_at') and now >= datetime.fromisoformat(n['delete_at']):
                    await _run_deletion(n)
            except Exception as e:
                logger.exception(f"Inactivity: processing notice for {n['user_id']} failed: {e}")


def find_inactive_users(days: int, now: datetime, verified: Optional[set] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Users whose every (non-suspended) VPS has been idle >= days. Admins / whitelisted / unverified are skipped."""
    admins = set(main_admin_ids) | set(admin_data.get('admins', []))
    out = {}
    for uid, lst in vps_data.items():
        if uid in admins or not lst:
            continue
        n = get_notice(uid)
        if n and n['status'] in ('pending', 'scheduled'):
            continue
        if any(v.get('whitelisted') for v in lst):
            continue
        eligible = [v for v in lst if not v.get('suspended')]
        if not eligible:
            continue
        idle_all = True
        for v in eligible:
            if verified is not None and v['container_name'] not in verified:
                idle_all = False; break
            act = get_activity(v['container_name'])
            if not act or (now - datetime.fromisoformat(act['last_active'])).total_seconds() < days * 86400:
                idle_all = False; break
        if idle_all:
            out[uid] = eligible
    return out


async def run_inactivity_audit(cfg: Dict[str, Any], dry: bool = False) -> Dict[str, Any]:
    async with _inact_lock():
        now = datetime.now()
        report = {'users': len(vps_data), 'vps': sum(len(l) for l in vps_data.values()), 'inactive': {},
                  'notified': [], 'dm_failed': [], 'deferred': 0, 'node_errors': []}
        usage = {}
        for nid in sorted({v.get('node_id', 1) for l in vps_data.values() for v in l}):
            try:
                usage.update(await sample_node_usage(nid))
            except Exception as e:
                report['node_errors'].append(f"node {nid}: {str(e)[:100]}")
                logger.warning(f"Inactivity: sampling node {nid} failed: {e}")
        verified = set()
        for l in vps_data.values():
            for v in l:
                u = usage.get(v['container_name'])
                if u is not None:
                    apply_usage_sample(v['container_name'], u['cpu_s'], now, cfg['cpu'])
                    verified.add(v['container_name'])
        set_setting('inactivity_last_sample', now.isoformat())
        inactive = find_inactive_users(cfg['days'], now, verified)
        report['inactive'] = {uid: [v['container_name'] for v in l] for uid, l in inactive.items()}
        if dry:
            return report
        attempts = 0
        for uid, l in inactive.items():
            if _recent_dm_fail(uid):
                report['dm_failed'].append(uid); continue
            if attempts >= INACTIVITY_MAX_NOTICES_PER_PASS:
                report['deferred'] += 1; continue
            attempts += 1
            ok, _why = await _send_notice(uid, l, cfg)
            (report['notified'] if ok else report['dm_failed']).append(uid)
            await asyncio.sleep(1.5)
        return report


@tasks.loop(minutes=10)
async def inactivity_loop():
    cfg = inactivity_cfg()
    if not cfg['enabled']:
        return
    try:
        await process_inactivity_notices(cfg)
        last, due = get_setting('inactivity_last_sample'), True
        if last:
            try:
                due = (datetime.now() - datetime.fromisoformat(last)).total_seconds() >= INACTIVITY_SAMPLE_MINUTES * 60 - 30
            except ValueError:
                due = True
        if due:
            await run_inactivity_audit(cfg)
    except Exception as e:
        logger.exception(f"Inactivity loop error: {e}")


@inactivity_loop.before_loop
async def _before_inactivity_loop():
    await bot.wait_until_ready()


@bot.listen('on_ready')
async def _nova_extras_on_ready():
    global _extras_started
    if _extras_started:
        return
    _extras_started = True
    bot.add_view(InactivityConfirmView())
    if not inactivity_loop.is_running():
        inactivity_loop.start()
    logger.info("NovaNodes extras ready (inactivity cleanup + relocate).")


@bot.listen('on_command')
async def _nova_track_vps_usage(ctx):
    """Owner used a VPS command => counts as 'in use'."""
    try:
        if ctx.command and ctx.command.name in ('manage', 'myvps', 'ssh', 'sshx', 'ports', 'manage-shared'):
            touch_user_activity(str(ctx.author.id))
    except Exception as e:
        logger.warning(f"usage tracking failed: {e}")


def _audit_report_embed(report: Dict[str, Any], dry: bool, cfg: Dict[str, Any]) -> discord.Embed:
    e = create_info_embed("🧹 Inactivity Check" + (" (dry run)" if dry else ""),
                          f"Checked **{report['vps']}** VPS of **{report['users']}** users. Idle threshold: **{cfg['days']} day(s)**.")
    inactive = report['inactive']
    add_field(e, "Inactive users", str(len(inactive)), True)
    if not dry:
        add_field(e, "DMs sent", str(len(report['notified'])), True)
        add_field(e, "DM failed", str(len(report['dm_failed'])), True)
    if inactive:
        lines = []
        for uid, names in list(inactive.items())[:10]:
            lines.append(f"<@{uid}> — " + ", ".join("`" + c + "`" for c in names))
        if len(inactive) > 10:
            lines.append(f"…and {len(inactive) - 10} more")
        add_field(e, "Who", "\n".join(lines))
    if report.get('deferred'):
        add_field(e, "Deferred", f"{report['deferred']} user(s) will be notified in the next pass.")
    if report['node_errors']:
        add_field(e, "⚠️ Node errors", "\n".join(report['node_errors'][:3]))
    return e


@bot.command(name='inactivity')
@is_admin()
async def inactivity_cmd(ctx, subcmd: str = 'status', *args):
    sub = (subcmd or 'status').lower()
    cfg = inactivity_cfg()
    P = PREFIX
    if sub in ('on', 'off', 'set') and str(ctx.author.id) not in main_admin_ids:
        await ctx.send(embed=create_error_embed("Access Denied", "Only a main admin can change inactivity settings.")); return

    if sub == 'status':
        notices = get_all_notices()
        pending = sum(1 for n in notices if n['status'] == 'pending')
        scheduled = sum(1 for n in notices if n['status'] == 'scheduled')
        last = str(get_setting('inactivity_last_sample') or 'never')[:19].replace('T', ' ')
        e = create_info_embed("🧹 Inactivity Cleanup", "Asks inactive users to confirm their VPS. No confirmation → stopped → deleted.")
        add_field(e, "Status", "✅ Enabled" if cfg['enabled'] else "❌ Disabled", True)
        add_field(e, "Idle threshold", f"{cfg['days']} day(s)", True)
        add_field(e, "Confirm window", f"{cfg['hours']} hour(s)", True)
        add_field(e, "Grace before delete", f"{cfg['grace']} hour(s)", True)
        add_field(e, "CPU = in use", f"{cfg['cpu']}% / day", True)
        add_field(e, "Notices", f"⏳ pending: {pending}\n🗑️ scheduled: {scheduled}", True)
        add_field(e, "Last check", last, True)
        add_field(e, "Commands", "\n".join([
            f"`{P}inactivity on|off`",
            f"`{P}inactivity set days|hours|grace|cpu <value>`",
            f"`{P}inactivity run [dry]` — check now",
            f"`{P}inactivity list` — pending / scheduled",
            f"`{P}inactivity notify @user` — send the DM now",
            f"`{P}inactivity cancel @user` — cancel + restore",
            f"`{P}inactivity exempt|unexempt @user`",
            f"`{P}inactivity preview` — see the DM",
        ]), False)
        await ctx.send(embed=e); return

    if sub in ('on', 'off'):
        set_setting('inactivity_enabled', 'true' if sub == 'on' else 'false')
        if sub == 'on':
            await ctx.send(embed=create_success_embed("Inactivity Cleanup Enabled",
                f"Tracking starts now. Nobody can be flagged until a VPS has been idle for **{cfg['days']} day(s)**.\nTest it with `{P}inactivity run dry` or `{P}inactivity notify @user`."))
        else:
            await ctx.send(embed=create_warning_embed("Inactivity Cleanup Disabled", "No new DMs, and pending notices are paused. Use `cancel @user` to restore anyone already stopped."))
        return

    if sub == 'set':
        rules = {'days': (1, 365, 'inactivity_days', int), 'hours': (1, 168, 'inactivity_hours', int),
                 'grace': (0, 168, 'inactivity_grace', int), 'cpu': (0.0, 100.0, 'inactivity_cpu', float)}
        if len(args) < 2 or args[0].lower() not in rules:
            await ctx.send(embed=create_error_embed("Usage", f"`{P}inactivity set <days|hours|grace|cpu> <value>`")); return
        key = args[0].lower(); lo, hi, skey, cast = rules[key]
        try:
            val = cast(args[1])
        except ValueError:
            await ctx.send(embed=create_error_embed("Invalid Value", "Enter a number.")); return
        if not lo <= val <= hi:
            await ctx.send(embed=create_error_embed("Out of Range", f"`{key}` must be between {lo} and {hi}.")); return
        set_setting(skey, str(val))
        await ctx.send(embed=create_success_embed("Updated", f"`{key}` = **{val}**")); return

    if sub == 'run':
        dry = any(a.lower() in ('dry', 'dry-run', 'test') for a in args)
        if not cfg['enabled'] and not dry:
            await ctx.send(embed=create_error_embed("Disabled", f"Enable it first with `{P}inactivity on` (or use `run dry`).")); return
        msg = await ctx.send(embed=create_info_embed("🧹 Inactivity Check", "Sampling nodes..."))
        report = await run_inactivity_audit(cfg, dry=dry)
        await msg.edit(embed=_audit_report_embed(report, dry, cfg)); return

    if sub == 'list':
        notices = get_all_notices()
        if not notices:
            await ctx.send(embed=create_info_embed("🧹 Inactivity Notices", "No pending or scheduled notices.")); return
        lines = []
        for n in notices:
            if n['status'] == 'scheduled' and n.get('delete_at'):
                lines.append(f"<@{n['user_id']}> • 🗑️ deletes {_ts(datetime.fromisoformat(n['delete_at']))} • {len(n['containers'])} VPS")
            else:
                lines.append(f"<@{n['user_id']}> • ⏳ deadline {_ts(datetime.fromisoformat(n['deadline']))} • {len(n['containers'])} VPS")
        await ctx.send(embed=create_info_embed("🧹 Inactivity Notices", "\n".join(lines)[:4000])); return

    if sub == 'preview':
        await ctx.send(embed=inactivity_embed(datetime.now() + timedelta(hours=cfg['hours']), cfg['hours'])); return

    uid = _uid_from_arg(args[0]) if args else None
    if sub in ('notify', 'cancel', 'exempt', 'unexempt'):
        if not uid:
            await ctx.send(embed=create_error_embed("Usage", f"`{P}inactivity {sub} @user`")); return
        lst = vps_data.get(uid)
        if sub != 'cancel' and not lst:
            await ctx.send(embed=create_error_embed("No VPS", "That user has no VPS.")); return

    if sub == 'notify':
        if not cfg['enabled']:
            await ctx.send(embed=create_error_embed("Disabled", f"Enable it first with `{P}inactivity on`.")); return
        async with _inact_lock():
            if get_notice(uid):
                await ctx.send(embed=create_error_embed("Already Active", "That user already has an active notice.")); return
            ok, why = await _send_notice(uid, [v for v in lst if not v.get('suspended')] or lst, cfg)
        if ok:
            await ctx.send(embed=create_success_embed("Notice Sent", f"Confirmation DM sent to <@{uid}>."))
        else:
            await ctx.send(embed=create_error_embed("DM Failed", f"Couldn't DM <@{uid}> ({why}). Their DMs may be closed."))
        return

    if sub == 'cancel':
        ok, restored, n = await confirm_inactivity(uid, by_admin=True)
        if not ok:
            await ctx.send(embed=create_info_embed("Nothing to Cancel", "That user has no active notice.")); return
        await _edit_notice_message(n, inactivity_closed_embed("An admin cancelled the cleanup. Your VPS is safe."), None)
        await ctx.send(embed=create_success_embed("Cancelled", f"Cleanup cancelled for <@{uid}>. Restarted {len(restored)} VPS.")); return

    if sub in ('exempt', 'unexempt'):
        flag = (sub == 'exempt')
        for v in lst:
            v['whitelisted'] = flag
        save_vps_data()
        if flag and get_notice(uid):
            ok, _r, n = await confirm_inactivity(uid, by_admin=True)
            if ok:
                await _edit_notice_message(n, inactivity_closed_embed("An admin cancelled the cleanup. Your VPS is safe."), None)
        await ctx.send(embed=create_success_embed("Exempt" if flag else "No Longer Exempt",
                       f"<@{uid}>'s VPS " + ("will never be flagged." if flag else "can be flagged again."))); return

    await ctx.send(embed=create_error_embed("Unknown Subcommand", f"Run `{P}inactivity` to see the options."))


# ---------------------------------------------------------------- relocate (adopt VPS from other LXC/LXD bots)
SNOWFLAKE_RE = re.compile(r'(?<!\d)(\d{17,20})(?!\d)')


def _parse_size_gb(val: Any) -> Optional[int]:
    if val is None:
        return None
    m = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*([A-Za-z%]*)\s*', str(val))
    if not m:
        return None
    num, unit = float(m.group(1)), m.group(2).lower()
    factors = {'': 1 / 2**30, 'b': 1 / 2**30, 'k': 1 / 2**20, 'kb': 1 / 2**20, 'kib': 1 / 2**20,
               'm': 1 / 1024, 'mb': 1 / 1024, 'mib': 1 / 1024, 'g': 1, 'gb': 1, 'gib': 1,
               't': 1024, 'tb': 1024, 'tib': 1024}
    if unit not in factors:
        return None
    gb = num * factors[unit]
    return max(1, int(round(gb))) if gb > 0 else None


def _parse_cpu_count(val: Any) -> Optional[int]:
    s = str(val).strip() if val is not None else ''
    if not s:
        return None
    if s.isdigit():
        return max(1, int(s))
    total = 0
    for part in s.split(','):
        part = part.strip()
        if re.fullmatch(r'\d+-\d+', part):
            a, b = (int(x) for x in part.split('-'))
            total += abs(b - a) + 1
        elif part.isdigit():
            total += 1
        else:
            return None
    return total or None


def detect_owner_id(inst: Dict[str, Any]) -> Optional[str]:
    """Discord ID of the owner: from the container name (most bots), else a user.* config key, else the description."""
    m = SNOWFLAKE_RE.search(inst.get('name') or '')
    if m:
        return m.group(1)
    cfg = inst.get('config') or {}
    for k in sorted(cfg):
        if k.startswith('user.') and isinstance(cfg[k], str):
            m = SNOWFLAKE_RE.search(cfg[k])
            if m:
                return m.group(1)
    m = SNOWFLAKE_RE.search(inst.get('description') or '')
    return m.group(1) if m else None


def guess_source_bot(name: str, owner_id: Optional[str]) -> str:
    prefix = name.split(owner_id)[0] if owner_id and owner_id in name else re.split(r'[-_.]', name)[0]
    prefix = re.sub(r'(?i)[-_]?vps[-_]?$', '', prefix.strip('-_ .'))
    return prefix or 'unknown'


def _os_version_from_config(cfg: Dict[str, Any]) -> str:
    os_name = str(cfg.get('image.os') or '').lower()
    ver = str(cfg.get('image.version') or cfg.get('image.release') or '')
    if os_name == 'ubuntu' and ver:
        return f"ubuntu:{ver}"
    if os_name and ver:
        return f"images:{os_name}/{ver}"
    return 'ubuntu:22.04'


def _norm_created(val: Any) -> str:
    try:
        return datetime.strptime(str(val)[:19], '%Y-%m-%dT%H:%M:%S').isoformat()
    except Exception:
        return datetime.now().isoformat()


async def scan_unmanaged() -> tuple[List[Dict[str, Any]], List[str]]:
    """All LXD containers on connected nodes that this bot does not manage yet (= created by other bots)."""
    registered = {v['container_name'] for lst in vps_data.values() for v in lst}
    found, errors, seen = [], [], set()
    for node in get_nodes():
        try:
            out = await execute_lxc("", "list --format json", timeout=90, node_id=node['id'])
            items = json.loads(out) if isinstance(out, str) and out.strip() else []
        except Exception as e:
            errors.append(f"{node['name']}: {str(e)[:120]}")
            continue
        for inst in items:
            name = inst.get('name')
            if inst.get('type', 'container') != 'container' or not name or name in registered or name in seen:
                continue
            seen.add(name)
            cfg = {**(inst.get('config') or {}), **(inst.get('expanded_config') or {})}
            dev = inst.get('expanded_devices') or inst.get('devices') or {}
            owner = detect_owner_id(inst)
            status = (inst.get('status') or '').lower()
            found.append({
                'name': name, 'node_id': node['id'], 'node_name': node['name'], 'owner_id': owner,
                'status': 'running' if status == 'running' else 'stopped',
                'ram': _parse_size_gb(cfg.get('limits.memory')), 'cpu': _parse_cpu_count(cfg.get('limits.cpu')),
                'disk': _parse_size_gb((dev.get('root') or {}).get('size')),
                'os_version': _os_version_from_config(cfg), 'source': guess_source_bot(name, owner),
                'created_at': _norm_created(inst.get('created_at')),
            })
    found.sort(key=lambda c: (c['owner_id'] is None, c['name']))
    return found, errors


async def _grant_vps_role(guild, uid: str):
    if not guild:
        return
    m = guild.get_member(int(uid))
    if not m:
        return
    r = await get_or_create_vps_role(guild)
    if r and r not in m.roles:
        try:
            await m.add_roles(r, reason=f"{BOT_NAME} VPS relocation")
        except discord.Forbidden:
            pass


async def adopt_container(cand: Dict[str, Any], owner_id: str, guild=None) -> tuple[bool, str, Optional[Dict[str, Any]]]:
    """Take over an existing LXD container: register it, then set up SSH + tunnel like a fresh VPS."""
    name, nid = cand['name'], cand['node_id']
    if any(x['container_name'] == name for lst in vps_data.values() for x in lst):
        return False, "Already managed by this bot.", None
    ram, cpu, disk = cand['ram'] or 1, cand['cpu'] or 1, cand['disk'] or 10
    v = {"container_name": name, "node_id": nid, "ram": f"{ram}GB", "cpu": str(cpu), "storage": f"{disk}GB",
         "config": f"{ram}GB RAM / {cpu} CPU / {disk}GB Disk", "os_version": cand['os_version'],
         "status": cand['status'], "suspended": False, "whitelisted": False, "suspension_history": [],
         "created_at": cand['created_at'], "shared_with": [], "root_password": "", "pinggy_address": None, "id": None}
    vps_data.setdefault(owner_id, []).append(v)
    try:
        save_vps_data()
    except Exception as e:
        vps_data[owner_id].remove(v)
        if not vps_data[owner_id]:
            vps_data.pop(owner_id, None)
        return False, f"Database error: {e}", None
    touch_activity(name)
    notes = []
    try:
        if v['status'] != 'running':
            await safe_start_container(name, nid)
            v['status'] = 'running'
            await asyncio.sleep(8)
        v['root_password'] = await setup_ssh_access(name, nid)
        v['pinggy_address'] = await establish_pinggy_tunnel(name, nid)
    except Exception as e:
        logger.error(f"Relocate: access setup failed for {name}: {e}")
        notes.append(f"access setup incomplete: {str(e)[:100]}")
    save_vps_data()
    await _grant_vps_role(guild, owner_id)
    logger.info(f"Relocate: adopted {name} (node {nid}) for {owner_id}")
    return True, "; ".join(notes) or "ok", v


def _relocated_embed(v: Dict[str, Any], number: int) -> discord.Embed:
    e = create_success_embed("VPS Relocated!", f"`{v['container_name']}` is now managed by **{BOT_NAME}**.")
    add_field(e, "VPS Details", f"**VPS ID:** #{number}\n**Container:** `{v['container_name']}`\n**Config:** {v['config']}\n**OS:** {v['os_version']}", False)
    pa = v.get('pinggy_address')
    if pa:
        th, tp = pa.split(":")
        add_field(e, "🔑 SSH Login", f"**Host:** `{th}`\n**Port:** `{tp}`\n**User:** `root`\n**Password:** `{v['root_password']}`\n\n```ssh root@{th} -p {tp}```", False)
    elif v.get('root_password'):
        add_field(e, "🔑 Root Password", f"`{v['root_password']}`\n⚠️ SSH tunnel failed — use `{PREFIX}manage` → 🔌 Reconnect Tunnel or `{PREFIX}sshx {number}`.", False)
    else:
        add_field(e, "⚠️ Access", f"SSH setup didn't finish. Use `{PREFIX}manage` → 🔌 Reconnect Tunnel or `{PREFIX}sshx {number}`.", False)
    add_field(e, "🖥️ SSHX (Web Terminal)", f"Run `{PREFIX}sshx {number}` or press 🖥️ SSHX in `{PREFIX}manage`.", False)
    return e


async def _deliver_relocation(owner_id: str, v: Dict[str, Any]) -> bool:
    number = vps_data[owner_id].index(v) + 1
    try:
        user = bot.get_user(int(owner_id)) or await bot.fetch_user(int(owner_id))
        await user.send(embed=_relocated_embed(v, number))
        return True
    except Exception as e:
        logger.warning(f"Relocate: couldn't DM {owner_id}: {e}")
        return False


class RelocateView(discord.ui.View):
    def __init__(self, requester_id: int, cands: List[Dict[str, Any]], is_admin: bool):
        super().__init__(timeout=900)
        self.requester_id, self.is_admin = requester_id, is_admin
        self.cands = cands[:20]
        self.all_btn = None
        for i, c in enumerate(self.cands):
            b = discord.ui.Button(label=f"🔄 #{i + 1}", disabled=not c['owner_id'], row=i // 5,
                                  style=discord.ButtonStyle.success if c['owner_id'] else discord.ButtonStyle.secondary)
            b.callback = lambda inter, idx=i: self.relocate_one(inter, idx)
            self.add_item(b)
        if sum(1 for c in self.cands if c['owner_id']) > 1:
            self.all_btn = discord.ui.Button(label="🔄 Relocate all", style=discord.ButtonStyle.primary, row=4)
            self.all_btn.callback = self.relocate_all
            self.add_item(self.all_btn)

    async def _guard(self, interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(embed=create_error_embed("Not Your Panel", f"Run `{PREFIX}relocate` yourself."), ephemeral=True)
            return False
        return True

    def _allowed(self, interaction, c) -> bool:
        return bool(c['owner_id']) and (self.is_admin or str(interaction.user.id) == c['owner_id'])

    async def _refresh(self, interaction):
        try:
            await interaction.message.edit(view=self)
        except Exception:
            pass

    async def relocate_one(self, interaction, idx: int):
        if not await self._guard(interaction):
            return
        c = self.cands[idx]
        if c.get('done'):
            await interaction.response.send_message(embed=create_info_embed("Already Done", "This VPS was already relocated."), ephemeral=True); return
        if not self._allowed(interaction, c):
            await interaction.response.send_message(embed=create_error_embed("Access Denied", "That VPS isn't yours."), ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        c['done'] = True
        btn = self.children[idx]; btn.disabled = True; btn.label = f"⏳ #{idx + 1}"
        await self._refresh(interaction)
        ok, note, v = await adopt_container(c, c['owner_id'], interaction.guild)
        if ok:
            btn.label = f"✅ #{idx + 1}"
            dm_ok = await _deliver_relocation(c['owner_id'], v)
            e = create_success_embed("Relocated", f"`{c['name']}` is now managed by **{BOT_NAME}**." + (f"\n⚠️ {note}" if note != "ok" else ""))
            if dm_ok:
                add_field(e, "Access", f"SSH details were sent to <@{c['owner_id']}> in DM.")
            else:
                add_field(e, "Access", f"Couldn't DM <@{c['owner_id']}>. Open `{PREFIX}manage` or use `{PREFIX}ssh` / `{PREFIX}sshx`.")
        else:
            c['done'] = False; btn.disabled = False; btn.label = f"❌ #{idx + 1}"
            e = create_error_embed("Relocate Failed", note)
        await self._refresh(interaction)
        await interaction.followup.send(embed=e, ephemeral=True)

    async def relocate_all(self, interaction):
        if not await self._guard(interaction):
            return
        todo = [(i, c) for i, c in enumerate(self.cands) if not c.get('done') and self._allowed(interaction, c)]
        if not todo:
            await interaction.response.send_message(embed=create_info_embed("Nothing to Relocate", "No eligible VPS left."), ephemeral=True); return
        await interaction.response.defer(ephemeral=True)
        for i, c in todo:
            c['done'] = True; self.children[i].disabled = True; self.children[i].label = f"⏳ #{i + 1}"
        if self.all_btn:
            self.all_btn.disabled = True
        await self._refresh(interaction)
        lines = []
        for i, c in todo:
            ok, note, v = await adopt_container(c, c['owner_id'], interaction.guild)
            if ok:
                self.children[i].label = f"✅ #{i + 1}"
                dm_ok = await _deliver_relocation(c['owner_id'], v)
                lines.append(f"✅ `{c['name']}`" + ("" if dm_ok else " (DM failed)"))
            else:
                c['done'] = False; self.children[i].disabled = False; self.children[i].label = f"❌ #{i + 1}"
                lines.append(f"❌ `{c['name']}` — {note}")
            await self._refresh(interaction)
        try:
            await interaction.followup.send(embed=create_info_embed("Relocate All", "\n".join(lines)), ephemeral=True)
        except Exception as e:
            logger.warning(f"Relocate: final followup failed: {e}")


@bot.command(name='relocate')
async def relocate_cmd(ctx, target: str = None, user: discord.Member = None):
    """Move VPS created by another LXC/LXD bot (SVM, EVM, ...) under this bot. Users: own VPS. Admins: everyone's."""
    requester = str(ctx.author.id)
    admin = _is_bot_admin(requester)
    owner_filter = None
    if target and user is None and admin:
        owner_filter = _uid_from_arg(target)
        if not owner_filter:
            await ctx.send(embed=create_error_embed("Usage", f"`{PREFIX}relocate` • `{PREFIX}relocate @user` • `{PREFIX}relocate <container> @user`")); return
    if target and user is not None and not admin:
        await ctx.send(embed=create_error_embed("Access Denied", "Only admins can relocate a VPS to another user.")); return
    status = await ctx.send(embed=create_info_embed("🔄 Relocate", "Scanning nodes for VPS created by other bots..."))
    cands, errors = await scan_unmanaged()

    if target and user is not None:  # admin: container + explicit owner
        c = next((x for x in cands if x['name'] == target), None)
        if not c:
            await status.edit(embed=create_error_embed("Not Found", f"`{target}` isn't an unmanaged container on any connected node.")); return
        ok, note, v = await adopt_container(c, str(user.id), ctx.guild)
        if not ok:
            await status.edit(embed=create_error_embed("Relocate Failed", note)); return
        dm_ok = await _deliver_relocation(str(user.id), v)
        e = create_success_embed("Relocated", f"`{target}` → {user.mention}" + (f"\n⚠️ {note}" if note != "ok" else ""))
        add_field(e, "Access", "SSH details sent in DM." if dm_ok else "Couldn't DM the user — they can use `" + PREFIX + "manage`.")
        await status.edit(embed=e); return

    if not admin:
        cands = [c for c in cands if c['owner_id'] == requester]
    elif owner_filter:
        cands = [c for c in cands if c['owner_id'] == owner_filter]
    if not cands:
        msg = ("No VPS from other bots were found for you." if not admin else "No unmanaged containers found.")
        e = create_info_embed("🔄 Relocate", msg + "\nIf your VPS runs on another server, ask an admin to add that server as a node first.")
        if errors:
            add_field(e, "⚠️ Node errors", "\n".join(errors[:3]))
        await status.edit(embed=e); return

    shown = cands[:20]
    lines = []
    for i, c in enumerate(shown, 1):
        owner = f"<@{c['owner_id']}>" if c['owner_id'] else "❓ owner unknown"
        icon = "🟢" if c['status'] == 'running' else "🔴"
        spec = f"{c['ram'] or '?'}GB RAM • {c['cpu'] or '?'} CPU • {c['disk'] or '?'}GB Disk"
        lines.append(f"**#{i}** `{c['name']}` — {owner}\n{icon} {c['status']} • ⚙️ {spec} • 📍 {c['node_name']} • 🤖 `{c['source']}`")
    desc = f"Found **{len(cands)}** VPS not managed by **{BOT_NAME}**. Press a button to relocate it in one click.\n\n" + "\n\n".join(lines)
    e = create_info_embed("🔄 Relocate VPS", desc)
    if len(cands) > len(shown):
        add_field(e, "More", f"{len(cands) - len(shown)} more — run the command again after relocating these.")
    if any(not c['owner_id'] for c in shown):
        add_field(e, "❓ Unknown owner", f"Use `{PREFIX}relocate <container> @user` to assign it.")
    add_field(e, "ℹ️ What happens", "The VPS keeps its data. It's registered here, started if stopped, and gets a new root password + SSH tunnel (sent by DM).")
    if errors:
        add_field(e, "⚠️ Node errors", "\n".join(errors[:3]))
    await status.edit(embed=e, view=RelocateView(ctx.author.id, cands, admin))



if __name__ == '__main__':
    if not DISCORD_TOKEN:
        print("❌ ERROR: DISCORD_TOKEN is empty!")
        print("   Check your .env file. It should contain:")
        print("   DISCORD_TOKEN=your_token_here")
        print(f"   Current directory: {os.getcwd()}")
        print(f"   .env exists: {os.path.exists('.env')}")
        exit(1)
    try:
        print(f"🚀 Starting {BOT_NAME}...")
        print(f"   Token length: {len(DISCORD_TOKEN)}")
        print(f"   Prefix: {PREFIX}")
        bot.run(DISCORD_TOKEN)
    except discord.LoginFailure:
        print("❌ Invalid DISCORD_TOKEN! Check your .env file.")
        print("   Get token from: https://discord.com/developers/applications")
        exit(1)
    except discord.PrivilegedIntentsRequired:
        print("❌ Intents not enabled! Go to Discord Developer Portal → Bot → enable:")
        print("   - Message Content Intent")
        print("   - Server Members Intent")
        print("   - Presence Intent")
        exit(1)
    except Exception as e:
        import traceback
        print(f"❌ STARTUP ERROR: {type(e).__name__}: {e}")
        traceback.print_exc()
        exit(1)
