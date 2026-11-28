import sys
import asyncio
import warnings
import os
import re
import time
import base64
import pickle
import io
import json
import secrets
import hmac
import hashlib
import shutil
import zipfile
import yt_dlp
from dotenv import load_dotenv
from aiohttp import web

# --- 1. WINDOWS ASYNCIO & WARNING FIX ---
if sys.platform == 'win32':
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# --- 2. PYTHON 3.14 PYROGRAM FIX (MUST BE BEFORE PYROGRAM IMPORT) ---
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

# --- 3. SAFE TO IMPORT PYROGRAM ---
from pyrogram import Client, filters, idle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram.errors import MessageNotModified

# Google Drive & Firebase API
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
import firebase_admin
from firebase_admin import credentials, firestore

load_dotenv()

# --- 4. CONFIG & AUTHENTICATION ---
API_ID = int(os.environ.get("API_ID", 0))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
HOST_URL = os.environ.get("HOST_URL", "http://127.0.0.1:8080").rstrip('/')
PORT = int(os.environ.get("PORT", 8080))
ADMIN_ID = 8614471201  

# --- 5. FIREBASE INITIALIZATION ---
db = None
FIREBASE_B64 = os.environ.get("FIREBASE_CRED_BASE64")

if FIREBASE_B64:
    try:
        cred_dict = json.loads(base64.b64decode(FIREBASE_B64).decode('utf-8'))
        cred = credentials.Certificate(cred_dict)
        if not firebase_admin._apps:
            firebase_admin.initialize_app(cred)
        db = firestore.client()
        print("✅ Firebase initialized successfully!")
    except Exception as e:
        print(f"❌ Firebase initialization failed: {e}")
else:
    print("⚠️ FIREBASE_CRED_BASE64 not found. Falling back to local storage.")

# --- FIREBASE DATABASE FUNCTIONS ---
def load_config():
    if db:
        doc = db.collection('settings').document('config').get()
        if doc.exists: return doc.to_dict()
        default_cfg = {"expire_hours": 6, "secret_salt": secrets.token_hex(16)}
        db.collection('settings').document('config').set(default_cfg)
        return default_cfg
    if os.path.exists("server_config.json"):
        with open("server_config.json", "r") as f: return json.load(f)
    return {"expire_hours": 6, "secret_salt": secrets.token_hex(16)}

def save_config(config):
    if db:
        db.collection('settings').document('config').set(config)
    else:
        with open("server_config.json", "w") as f: json.dump(config, f)

def load_authorized_users():
    base_users = set(x.strip() for x in os.environ.get("AUTHORIZED_USERS", str(ADMIN_ID)).split(",") if x.strip())
    if db:
        doc = db.collection('settings').document('users').get()
        if doc.exists: 
            firebase_users = set(str(x) for x in doc.to_dict().get('whitelist', []))
            return base_users.union(firebase_users)
        db.collection('settings').document('users').set({'whitelist': list(base_users)})
        return base_users
    return base_users

def add_authorized_user(new_id):
    AUTHORIZED_USERS.add(str(new_id))
    if db: db.collection('settings').document('users').set({'whitelist': list(AUTHORIZED_USERS)})

def remove_authorized_user(remove_id):
    remove_id = str(remove_id)
    if remove_id == str(ADMIN_ID): return False  # Cannot remove admin
    AUTHORIZED_USERS.discard(remove_id)
    if db: db.collection('settings').document('users').set({'whitelist': list(AUTHORIZED_USERS)})
    return True

# --- GROUP & COOKIE TRACKING LOGIC ---
def register_group_if_new(chat_id, chat_title):
    if not db or chat_id > 0: return 
    doc_ref = db.collection('groups').document(str(chat_id))
    if not doc_ref.get().exists:
        doc_ref.set({'name': chat_title, 'status': 'OFF'})

def get_all_groups():
    if not db: return []
    return [{"id": doc.id, **doc.to_dict()} for doc in db.collection('groups').stream()]

def toggle_group(chat_id):
    if not db: return
    doc_ref = db.collection('groups').document(str(chat_id))
    doc = doc_ref.get()
    if doc.exists:
        current = doc.to_dict().get('status', 'OFF')
        doc_ref.update({'status': 'ON' if current == 'OFF' else 'OFF'})

def is_group_on(chat_id):
    if not db: return False
    doc = db.collection('groups').document(str(chat_id)).get()
    return doc.exists and doc.to_dict().get('status') == 'ON'

def get_all_cookie_platforms():
    if not db: return ["youtube"]
    doc = db.collection('settings').document('cookies').get()
    if doc.exists:
        return list(doc.to_dict().keys())
    return ["youtube"]

def save_cookies_to_firebase(cookie_text, platform):
    if not db: return
    db.collection('settings').document('cookies').set({platform.lower(): cookie_text}, merge=True)

# Initialization
server_config = load_config()
AUTHORIZED_USERS = load_authorized_users()

def is_authorized_func(_, __, message):
    if not message.from_user: return False
    return str(message.from_user.id) in AUTHORIZED_USERS

is_authorized = filters.create(is_authorized_func)

# --- GLOBAL UI ELEMENTS ---
CANCEL_KB = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel Task", callback_data="cancel_task")]])

def get_secure_stream_link(uid, msg_id):
    expire_time = int(time.time()) + (server_config["expire_hours"] * 3600)
    data = f"{uid}_{msg_id}_{expire_time}".encode()
    sig = hmac.new(server_config["secret_salt"].encode(), data, hashlib.sha256).hexdigest()[:16]
    return f"{HOST_URL}/stream/{uid}/{msg_id}?exp={expire_time}&sig={sig}"

# --- BASE64 GOOGLE SECRETS ---
def reconstruct_secrets():
    cred_b64 = os.environ.get("CRED_JSON_BASE64")
    token_b64 = os.environ.get("TOKEN_PICKLE_BASE64")
    if cred_b64 and not os.path.exists("credentials.json"):
        with open("credentials.json", "wb") as f: f.write(base64.b64decode(cred_b64))
    if token_b64 and not os.path.exists("token.pickle"):
        with open("token.pickle", "wb") as f: f.write(base64.b64decode(token_b64))

reconstruct_secrets()
app = Client("smart_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
user_states = {}
_last_progress_update = {}
_page_tokens = {}  # Stores Drive page tokens by short numeric key (avoids 64-byte callback_data limit)
_page_token_counter = 0

class CancelTask(Exception): pass

# --- DYNAMIC GOOGLE DRIVE LOGIC ---
def get_drive_service():
    creds = None
    if os.path.exists('token.pickle'):
        with open('token.pickle', 'rb') as token: creds = pickle.load(token)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token: creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file('credentials.json', ['https://www.googleapis.com/auth/drive'])
            creds = flow.run_local_server(port=0)
        with open('token.pickle', 'wb') as token: pickle.dump(creds, token)
    return build('drive', 'v3', credentials=creds)

def get_or_create_folder(service, folder_name):
    query = f"mimeType='application/vnd.google-apps.folder' and name='{folder_name}' and trashed=false"
    results = service.files().list(q=query, spaces='drive', fields='files(id, name)', supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
    items = results.get('files', [])
    if items: return items[0]['id']
    else:
        folder = service.files().create(body={'name': folder_name, 'mimeType': 'application/vnd.google-apps.folder'}, fields='id', supportsAllDrives=True).execute()
        return folder.get('id')

def set_public_permissions(service, file_id):
    try: service.permissions().create(fileId=file_id, body={'type': 'anyone', 'role': 'reader'}, supportsAllDrives=True).execute()
    except Exception: pass

def get_readable_size(size):
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size < 1024: return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"

async def progress_callback(current, total, status_msg, start_time, action, uid):
    if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled by user")
    now = time.time()
    elapsed = now - start_time

    # Reliable throttle: update every 3 seconds, always update on completion
    progress_key = f"{uid}_{id(status_msg)}"
    if current != total and now - _last_progress_update.get(progress_key, 0) < 3:
        return
    _last_progress_update[progress_key] = now
    if current == total:
        _last_progress_update.pop(progress_key, None)

    percentage = current * 100 / total if total else 0
    speed = current / elapsed if elapsed > 0 else 0
    eta_text = ""
    if speed > 0 and total > 0 and current < total:
        remaining_secs = (total - current) / speed
        if remaining_secs < 60:
            eta_text = f"⏱️ **ETA:** ~{int(remaining_secs)}s"
        else:
            eta_text = f"⏱️ **ETA:** ~{int(remaining_secs // 60)}m {int(remaining_secs % 60)}s"

    filled = int(percentage // 5)
    bar = "█" * filled + "░" * (20 - filled)
    text = (
        f"🚀 **{action}**\n\n"
        f"`{bar}` **{percentage:.1f}%**\n\n"
        f"⚡ **Speed:** {get_readable_size(speed)}/s\n"
        f"📦 {get_readable_size(current)} / {get_readable_size(total)}\n"
        f"{eta_text}"
    )

    try: await status_msg.edit_text(text, reply_markup=CANCEL_KB)
    except MessageNotModified: pass
    except Exception: pass


# --- RESTORED TELEGRAM BOT COMMANDS ---
@app.on_message(filters.command("start") & is_authorized)
async def start_cmd(client, message):
    if message.chat.id < 0:
        register_group_if_new(message.chat.id, message.chat.title)

    kb = [
        [InlineKeyboardButton("🔗 Download from Link", callback_data="start_download_link")],
        [InlineKeyboardButton("🗜️ Unzip Files / Link", callback_data="start_unzip")],
        [InlineKeyboardButton("📁 Browse Files", callback_data="browse_0"),
         InlineKeyboardButton("🔎 Search", callback_data="search_input")],
        [InlineKeyboardButton("🚀 Speedtest", callback_data="speedtest"),
         InlineKeyboardButton("💾 Storage", callback_data="check_storage")]
    ]
    if message.from_user.id == ADMIN_ID:
        kb.append([InlineKeyboardButton("⚙️ Admin Settings", callback_data="admin_panel")])

    await message.reply_text(
        "🎬 **Smart Media Manager**\n"
        "━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Your personal cloud media toolkit.\n"
        "Download, upload, stream — all in one place.\n\n"
        "👇 **Choose an option to get started:**",
        reply_markup=InlineKeyboardMarkup(kb)
    )


# --- ENGINE A: THE TORRENT / MAGNET DOWNLOADER ---
async def execute_magnet_download(client, status_msg, uid, magnet_link, custom_name, folder_name=None, folder_id=None, destination="drive", chat_id=None):
    user_states[uid] = {"cancel": False, "chat_id": chat_id}
    
    if sys.platform != 'win32' and not os.path.exists("./aria2c"):
        try:
            await status_msg.edit_text("⚙️ **Installing Torrent Engine (First time setup)...**\n_Please wait a few seconds._", reply_markup=CANCEL_KB)
            import urllib.request
            import tarfile
            loop = asyncio.get_event_loop()
            url = "https://github.com/P3TERX/Aria2-Pro-Core/releases/download/1.36.0_2021.08.22/aria2-1.36.0-static-linux-amd64.tar.gz"
            await loop.run_in_executor(None, urllib.request.urlretrieve, url, "aria2.tar.gz")
            def extract_linux():
                with tarfile.open("aria2.tar.gz", "r:gz") as tar:
                    tar.extractall()
                os.chmod("aria2c", 0o755)
                os.remove("aria2.tar.gz")
            await loop.run_in_executor(None, extract_linux)
        except Exception as e:
            await status_msg.edit_text(f"❌ **Engine Install Failed:** {e}")
            return
            
    aria2_cmd = "./aria2c" if os.path.exists("./aria2c") else "aria2c"

    download_dir = f"./torrent_{uid}_{int(time.time())}"
    os.makedirs(download_dir, exist_ok=True)
    
    try:
        await status_msg.edit_text(f"🧲 **Connecting to BitTorrent Network...**\n_(Gathering metadata and searching for peers...)_", reply_markup=CANCEL_KB)
    except MessageNotModified:
        pass
        
    try:
        cmd = [
            aria2_cmd, 
            "--dir", download_dir, 
            "--seed-time=0", 
            "--max-overall-upload-limit=10K", 
            "--bt-save-metadata=true", 
            "--bt-metadata-only=false",
            "--summary-interval=3",
            magnet_link
        ]
        
        process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        last_update = time.time()
        while True:
            if user_states.get(uid, {}).get("cancel"):
                process.terminate()
                raise CancelTask("Cancelled by user")

            line = await process.stdout.readline()
            if not line: break
                
            line_str = line.decode('utf-8').strip()
            if "[#" in line_str and "DL:" in line_str and time.time() - last_update > 3:
                try:
                    progress_data = re.search(r'\[#.*? (.*?)/(.*?)\((.*?)%\).*?DL:(.*?) ETA:(.*?)\]', line_str)
                    if progress_data:
                        dl_now, dl_total, percent, speed, eta = progress_data.groups()
                        filled = int(float(percent) // 5)
                        bar = "█" * filled + "░" * (20 - filled)
                        text = f"🧲 **Downloading Torrent**\n\n`{bar}` **{percent}%**\n\n⚡ **Speed:** {speed}/s\n⏳ **ETA:** {eta}\n📦 {dl_now} / {dl_total}"
                        await status_msg.edit_text(text, reply_markup=CANCEL_KB)
                        last_update = time.time()
                except MessageNotModified: pass
                except Exception: pass

        await process.wait()
        if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled by user")

        items = os.listdir(download_dir)
        if not items: raise Exception("Torrent download failed or returned no files.")
            
        try: await status_msg.edit_text("⚙️ **Download complete! Preparing to process...**", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        if len(items) > 1 or os.path.isdir(os.path.join(download_dir, items[0])):
            final_file_path = f"./{custom_name}.zip"
            upload_name = f"{custom_name}.zip"
            
            try: 
                await status_msg.edit_text("🚀 **Zipping files using Native Linux Engine...**\n_(Bypassing Python for maximum speed)_", reply_markup=CANCEL_KB)
            except MessageNotModified: 
                pass
            
            process = await asyncio.create_subprocess_exec(
                "zip", "-r", "-0", os.path.abspath(final_file_path), ".",
                cwd=download_dir,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            
            while True:
                if user_states.get(uid, {}).get("cancel"):
                    process.terminate()
                    raise CancelTask("Cancelled by user")
                
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue 
            
            if process.returncode != 0 and process.returncode != 12: 
                _, stderr = await process.communicate()
                raise Exception(f"Linux Zip Engine Error: {stderr.decode('utf-8', errors='ignore')}")
        else:
            final_file_path = os.path.join(download_dir, items[0])
            upload_name = items[0]
            if custom_name != "download":
                new_path = os.path.join(download_dir, custom_name)
                os.rename(final_file_path, new_path)
                final_file_path = new_path
                upload_name = custom_name

        try: await status_msg.edit_text(f"📤 **Torrent Processed! Commencing Upload...**", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        drive_service = get_drive_service() if destination in ["drive", "both"] else None
        
        drive_link, tg_stream_link, tg_uploaded = "", "", False

        if destination in ["drive", "both"]:
            target_folder = folder_id
            if not target_folder:
                target_folder = get_or_create_folder(drive_service, folder_name if folder_name else "movie")
                
            file_metadata = {'name': upload_name, 'parents': [target_folder]}
            media_body = MediaFileUpload(final_file_path, resumable=True, chunksize=1024*1024*5)
            request = drive_service.files().create(body=file_metadata, media_body=media_body, supportsAllDrives=True)
            
            start_t = time.time()
            response = None
            total_size = os.path.getsize(final_file_path)
            
            while response is None:
                if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
                status, response = request.next_chunk()
                if status: await progress_callback(status.resumable_progress, total_size, status_msg, start_t, "Uploading Torrent to Drive", uid)
            
            file_id = response.get('id')
            set_public_permissions(drive_service, file_id)
            drive_link = f"https://drive.google.com/uc?export=download&id={file_id}"

        if destination in ["tg", "both"]:
            try: await status_msg.edit_text("📤 **Preparing Telegram upload...**", reply_markup=CANCEL_KB)
            except MessageNotModified: pass
            
            sent_msg = await client.send_document(uid, document=final_file_path, caption=f"🧲 `{upload_name}`", progress=progress_callback, progress_args=(status_msg, time.time(), "Uploading to Telegram", uid))
            tg_stream_link = get_secure_stream_link(uid, sent_msg.id)
            tg_uploaded = True
            await status_msg.delete()

        success_text = f"✅ **Torrent Success!**\n📁 Saved as: `{upload_name}`\n"
        if drive_link: success_text += f"\n🚀 **Google Drive Link:**\n`{drive_link}`\n"
        if tg_uploaded: success_text += f"\n🔗 **Telegram Stream/DL Link:**\n`{tg_stream_link}`"

        try: await client.send_message(uid, success_text)
        except: pass

        if chat_id and str(chat_id).startswith("-") and str(chat_id) != str(uid) and is_group_on(chat_id):
            await client.send_message(chat_id, f"📥 **Torrent Download Completed!**\n" + success_text)

    except CancelTask:
        try: await status_msg.edit_text("🛑 **Torrent Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ **Torrent Error:** {str(e)}")
        except MessageNotModified: pass
    finally:
        if os.path.exists(download_dir): shutil.rmtree(download_dir, ignore_errors=True)
        if 'final_file_path' in locals() and os.path.exists(final_file_path):
            try: os.remove(final_file_path)
            except: pass


# --- ENGINE B: THE DIRECT LINK / YOUTUBE DOWNLOADER ---
async def execute_ytdlp_download(client, status_msg, uid, url, file_name, folder_name=None, folder_id=None, destination="drive", chat_id=None):
    temp_path = f"./{file_name}"
    user_states[uid] = {"cancel": False, "chat_id": chat_id} 
    dl_state = {'current': 0, 'total': 0, 'speed': 0, 'status': 'downloading'}
    
    def ytdl_progress_hook(d):
        if user_states.get(uid, {}).get("cancel"): raise Exception("Cancelled by user")
        if d['status'] == 'downloading':
            dl_state['current'] = d.get('downloaded_bytes', 0)
            dl_state['total'] = d.get('total_bytes', 0) or d.get('total_bytes_estimate', 0)
            dl_state['speed'] = d.get('speed', 0)
        elif d['status'] == 'finished':
            dl_state['status'] = 'finished'

    async def update_telegram_progress():
        while dl_state['status'] != 'finished':
            if user_states.get(uid, {}).get("cancel"): break
            current = dl_state.get('current', 0)
            total = dl_state.get('total', 0)
            speed = dl_state.get('speed', 0) or 0
            
            if total > 0:
                percentage = current * 100 / total
                filled = int(percentage // 5)
                bar = "█" * filled + "░" * (20 - filled)
                eta = ""
                if speed > 0 and current < total:
                    rem = (total - current) / speed
                    eta = f"\n⏱️ **ETA:** ~{int(rem // 60)}m {int(rem % 60)}s" if rem >= 60 else f"\n⏱️ **ETA:** ~{int(rem)}s"
                text = f"🚀 **Downloading from Web**\n\n`{bar}` **{percentage:.1f}%**\n\n⚡ **Speed:** {get_readable_size(speed)}/s\n📦 {get_readable_size(current)} / {get_readable_size(total)}{eta}"
                try: await status_msg.edit_text(text, reply_markup=CANCEL_KB)
                except MessageNotModified: pass
                except Exception: pass
            await asyncio.sleep(3) 

    active_platform = None
    temp_cookie_path = f"./temp_cookies_{uid}.txt"

    try:
        drive_service = get_drive_service() if destination in ["drive", "both"] else None
        display_folder = "N/A (Direct to Telegram)"
        
        if destination in ["drive", "both"]:
            if folder_id is None:
                folder_id = get_or_create_folder(drive_service, folder_name if folder_name else "movie")
                display_folder = folder_name if folder_name else "movie"
            else:
                display_folder = "Custom Folder (via Link)"
        
        try: await status_msg.edit_text(f"⏳ **Starting Download:** `{file_name}`\n_(Gathering metadata...)_", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        if db:
            doc = db.collection('settings').document('cookies').get()
            if doc.exists:
                saved_platforms = doc.to_dict()
                for p_name, p_cookies in saved_platforms.items():
                    is_match = p_name.lower() in url.lower()
                    if p_name.lower() == "youtube" and "youtu.be" in url.lower():
                        is_match = True
                        
                    if is_match and p_cookies:
                        active_platform = p_name
                        with open(temp_cookie_path, "w", encoding="utf-8") as f:
                            if not p_cookies.strip().startswith("# Netscape HTTP"):
                                f.write("# Netscape HTTP Cookie File\n\n")
                            f.write(p_cookies)
                        break

        ydl_opts = {
            'outtmpl': temp_path, 
            'format': 'best', 
            'progress_hooks': [ytdl_progress_hook], 
            'noprogress': True,
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            },
            'sleep_requests': 1 
        }
        
        if os.path.exists(temp_cookie_path):
            ydl_opts['cookiefile'] = temp_cookie_path
            
        loop = asyncio.get_event_loop()
        
        updater_task = asyncio.create_task(update_telegram_progress())
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            await loop.run_in_executor(None, lambda: ydl.download([url]))
            
        dl_state['status'] = 'finished'
        await updater_task 
        
        if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled by user")

        drive_link = ""
        tg_stream_link = ""
        tg_uploaded = False

        if destination in ["drive", "both"]:
            try: await status_msg.edit_text("🛰 **Download complete! Connecting to Drive...**", reply_markup=CANCEL_KB)
            except MessageNotModified: pass
            
            file_metadata = {'name': file_name, 'parents': [folder_id]}
            media_body = MediaFileUpload(temp_path, resumable=True, chunksize=1024*1024*5)
            request = drive_service.files().create(body=file_metadata, media_body=media_body, supportsAllDrives=True)
            
            start_t = time.time()
            response = None
            total_size = os.path.getsize(temp_path)
            
            while response is None:
                if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
                status, response = request.next_chunk()
                if status: await progress_callback(status.resumable_progress, total_size, status_msg, start_t, "Uploading to Drive", uid)
            
            file_id = response.get('id')
            set_public_permissions(drive_service, file_id)
            drive_link = f"https://drive.google.com/uc?export=download&id={file_id}"
            
            user_states[uid]['tg_upload_decision'] = 'waiting'
            prompt_kb = [
                [InlineKeyboardButton("✈️ Yes, Upload to Telegram", callback_data="tg_upload_yes")],
                [InlineKeyboardButton("❌ No, I'm good", callback_data="tg_upload_no")]
            ]
            try: await status_msg.edit_text("✅ **Drive Upload Complete!**\n\n⏳ **Choose an option within 30 seconds:**\nDo you also want to upload this file to Telegram?", reply_markup=InlineKeyboardMarkup(prompt_kb))
            except MessageNotModified: pass
            
            for _ in range(30):
                if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
                if user_states.get(uid, {}).get('tg_upload_decision') != 'waiting': break
                await asyncio.sleep(1)
            
            decision = user_states.get(uid, {}).get('tg_upload_decision', 'waiting')
            if decision == 'yes': destination = 'both'
            else: 
                try: await status_msg.edit_text("⏳ **Telegram upload skipped.**")
                except MessageNotModified: pass

        if destination in ["tg", "both"]:
            try: await status_msg.edit_text("📤 **Preparing final Telegram upload...**", reply_markup=CANCEL_KB)
            except MessageNotModified: pass
            
            sent_msg = await client.send_video(uid, video=temp_path, caption=f"☁️ `{file_name}`\n📁 Folder: {display_folder}", progress=progress_callback, progress_args=(status_msg, time.time(), "Uploading to Telegram", uid))
            tg_stream_link = get_secure_stream_link(uid, sent_msg.id)
            tg_uploaded = True
            await status_msg.delete()

        success_text = f"✅ **Success!**\n📁 Saved as: `{file_name}`\n"
        if drive_link: success_text += f"📂 Folder: `{display_folder}`\n\n🚀 **Google Drive Link:**\n`{drive_link}`\n\n"
        if tg_uploaded: success_text += f"🔗 **VLC Stream Link:**\n`{tg_stream_link}`"

        try: await client.send_message(uid, success_text)
        except: pass

        if chat_id and str(chat_id).startswith("-") and str(chat_id) != str(uid) and is_group_on(chat_id):
            await client.send_message(chat_id, f"📥 **Download Completed!**\n" + success_text)

    except CancelTask:
        try: await status_msg.edit_text("🛑 **Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        if "Cancelled by user" in str(e):
            try: await status_msg.edit_text("🛑 **Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
            except MessageNotModified: pass
        else:
            try: await status_msg.edit_text(f"❌ **Error:** {str(e)}")
            except MessageNotModified: pass
    finally:
        if os.path.exists(temp_path):
            try: os.remove(temp_path)
            except Exception: pass
            
        if os.path.exists(temp_cookie_path):
            try:
                if active_platform:
                    with open(temp_cookie_path, "r", encoding="utf-8") as f:
                        updated_cookies = f.read()
                    save_cookies_to_firebase(updated_cookies, active_platform)
                os.remove(temp_cookie_path)
            except Exception: pass


# --- ENGINE C: BATCH EXTRACTION & TWO-PHASE UPLOAD ---
async def execute_batch_extraction(client, status_msg, uid, msg_ids, folder_name=None, folder_id=None, destination="drive", chat_id=None):
    user_states[uid] = {"cancel": False, "chat_id": chat_id}
    batch_dir = f"./batch_dl_{uid}_{int(time.time())}"
    extract_dir = f"./extract_{uid}_{int(time.time())}"
    os.makedirs(batch_dir, exist_ok=True)
    os.makedirs(extract_dir, exist_ok=True)
    
    success = False
    try:
        # Phase 1: Download files
        total_files = len(msg_ids)
        for i, mid in enumerate(msg_ids):
            if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
            orig_msg = await client.get_messages(uid, mid)
            media = orig_msg.video or orig_msg.document
            fname = getattr(media, "file_name", f"file_{i}")
            fpath = os.path.join(batch_dir, fname)
            
            await client.download_media(orig_msg, file_name=fpath, progress=progress_callback, progress_args=(status_msg, time.time(), f"Downloading Part {i+1}/{total_files}", uid))
        
        # Phase 2: Extract files
        try: await status_msg.edit_text("🗜️ **Extracting archive(s) using 7z...**\n_(Stitching split parts together...)_", reply_markup=CANCEL_KB)
        except: pass
        
        downloaded_files = sorted(os.listdir(batch_dir))
        archives_to_extract = []
        for f in downloaded_files:
            if f.endswith((".zip", ".rar", ".7z", ".001", ".tar")):
                archives_to_extract.append(f)
        
        if not archives_to_extract:
            for f in downloaded_files:
                shutil.move(os.path.join(batch_dir, f), os.path.join(extract_dir, f))
        else:
            for arch in archives_to_extract:
                if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
                arch_path = os.path.join(batch_dir, arch)
                
                process = await asyncio.create_subprocess_exec(
                    "./7zz", "x", arch_path, f"-o{extract_dir}", "-y",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                while True:
                    if user_states.get(uid, {}).get("cancel"):
                        process.terminate()
                        raise CancelTask("Cancelled by user")
                    try:
                        await asyncio.wait_for(process.wait(), timeout=1.0)
                        break
                    except asyncio.TimeoutError:
                        continue

        # --- 🔥 MID-PROCESS CLEANUP ---
        try: await status_msg.edit_text("🧹 **Clearing temporary split parts...**\n_(Freeing up server space to prevent crashes)_", reply_markup=CANCEL_KB)
        except: pass
        shutil.rmtree(batch_dir, ignore_errors=True)

        # --- DEEP EXTRACTION LOGIC ---
        nested_archives = []
        for root, _, files in os.walk(extract_dir):
            for file in files:
                if file.endswith((".zip", ".rar", ".7z", ".tar")):
                    nested_archives.append(os.path.join(root, file))
                    
        if nested_archives:
            try: await status_msg.edit_text("🗜️ **Nested Archive Detected!**\n_(Performing deep extraction...)_", reply_markup=CANCEL_KB)
            except: pass
            for nested in nested_archives:
                process = await asyncio.create_subprocess_exec(
                    "./7zz", "x", nested, f"-o{os.path.dirname(nested)}", "-y",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                await process.wait()
                try: os.remove(nested) 
                except: pass

        extracted_files = []
        for root, _, files in os.walk(extract_dir):
            for file in files:
                extracted_files.append(os.path.join(root, file))
        
        if not extracted_files:
            raise Exception("No files were found after extraction. (Make sure build.sh installed 7zz!)")
        
        # Phase 3: Pause and ask user what to do with the extracted files
        user_states[uid]["extract_dir"] = extract_dir
        user_states[uid]["target_folder_id"] = folder_id
        user_states[uid]["destination"] = destination
        user_states[uid]["batch_folder_name"] = folder_name if folder_name else "Batch_Upload"
        
        kb = [
            [InlineKeyboardButton("📤 Upload Files Separately", callback_data="batch_up_sep")],
            [InlineKeyboardButton("🗜️ Zip / Merge into One File", callback_data="batch_up_zip")],
            [InlineKeyboardButton("❌ Cancel & Cleanup", callback_data="batch_up_cancel")]
        ]
        
        text = (
            f"✅ **Extraction Complete!**\n"
            f"📦 Found **{len(extracted_files)}** original file(s) inside.\n\n"
            f"_(Note: Split parts like .001 and .002 were successfully stitched together during extraction.)_\n\n"
            f"**How would you like to upload them?**"
        )
        await status_msg.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
        success = True
        
    except CancelTask:
        try: await status_msg.edit_text("🛑 **Batch Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ **Batch Error:** {str(e)}")
        except MessageNotModified: pass
    finally:
        shutil.rmtree(batch_dir, ignore_errors=True) 
        if not success:
            shutil.rmtree(extract_dir, ignore_errors=True)


# --- ENGINE D: THE LINK EXTRACTOR (WITH FORCE EXTRACTION BYPASS) ---
async def execute_link_extraction(client, status_msg, uid, url, folder_name=None, folder_id=None, destination="drive", chat_id=None):
    user_states[uid] = {"cancel": False, "chat_id": chat_id}
    batch_dir = f"./batch_dl_{uid}_{int(time.time())}"
    extract_dir = f"./extract_{uid}_{int(time.time())}"
    os.makedirs(batch_dir, exist_ok=True)
    os.makedirs(extract_dir, exist_ok=True)
    temp_cookie_path = f"./temp_cookies_extract_{uid}.txt"
    active_platform = None
    
    success = False
    try:
        # Phase 1: Download via yt-dlp to isolated batch_dir
        try: await status_msg.edit_text(f"⏳ **Downloading Archive...**\n_(Fetching from link...)_", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        dl_state = {'current': 0, 'total': 0, 'speed': 0, 'status': 'downloading'}
        
        def ytdl_progress_hook(d):
            if user_states.get(uid, {}).get("cancel"): raise Exception("Cancelled by user")
            if d['status'] == 'downloading':
                dl_state['current'] = d.get('downloaded_bytes', 0)
                dl_state['total'] = d.get('total_bytes', 0) or d.get('total_bytes_estimate', 0)
                dl_state['speed'] = d.get('speed', 0)
            elif d['status'] == 'finished':
                dl_state['status'] = 'finished'

        async def update_telegram_progress():
            while dl_state['status'] != 'finished':
                if user_states.get(uid, {}).get("cancel"): break
                current = dl_state.get('current', 0)
                total = dl_state.get('total', 0)
                speed = dl_state.get('speed', 0) or 0
                
                if total > 0:
                    percentage = current * 100 / total
                    filled = int(percentage // 5)
                    bar = "█" * filled + "░" * (20 - filled)
                    eta = ""
                    if speed > 0 and current < total:
                        rem = (total - current) / speed
                        eta = f"\n⏱️ **ETA:** ~{int(rem // 60)}m {int(rem % 60)}s" if rem >= 60 else f"\n⏱️ **ETA:** ~{int(rem)}s"
                    text = f"🚀 **Downloading Archive**\n\n`{bar}` **{percentage:.1f}%**\n\n⚡ **Speed:** {get_readable_size(speed)}/s\n📦 {get_readable_size(current)} / {get_readable_size(total)}{eta}"
                    try: await status_msg.edit_text(text, reply_markup=CANCEL_KB)
                    except MessageNotModified: pass
                    except Exception: pass
                await asyncio.sleep(3) 

        # Setup Cookies if needed
        if db:
            doc = db.collection('settings').document('cookies').get()
            if doc.exists:
                saved_platforms = doc.to_dict()
                for p_name, p_cookies in saved_platforms.items():
                    is_match = p_name.lower() in url.lower()
                    if p_name.lower() == "youtube" and "youtu.be" in url.lower():
                        is_match = True
                        
                    if is_match and p_cookies:
                        active_platform = p_name
                        with open(temp_cookie_path, "w", encoding="utf-8") as f:
                            if not p_cookies.strip().startswith("# Netscape HTTP"):
                                f.write("# Netscape HTTP Cookie File\n\n")
                            f.write(p_cookies)
                        break

        ydl_opts = {
            'outtmpl': f'{batch_dir}/%(title)s.%(ext)s', 
            'format': 'best', 
            'progress_hooks': [ytdl_progress_hook], 
            'noprogress': True,
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            },
            'sleep_requests': 1 
        }
        
        if os.path.exists(temp_cookie_path):
            ydl_opts['cookiefile'] = temp_cookie_path
            
        loop = asyncio.get_event_loop()
        updater_task = asyncio.create_task(update_telegram_progress())
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            await loop.run_in_executor(None, lambda: ydl.download([url]))
            
        dl_state['status'] = 'finished'
        await updater_task 
        
        if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled by user")

        # Phase 2: Force Extraction (Bypassing File Extension Check)
        try: await status_msg.edit_text("🗜️ **Extracting archive(s) using 7z...**\n_(Forcing extraction logic...)_", reply_markup=CANCEL_KB)
        except: pass
        
        downloaded_files = sorted(os.listdir(batch_dir))
        
        # We attempt to extract EVERY file downloaded, regardless of its extension (.zip, .mp4, .unknown)
        for arch in downloaded_files:
            if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
            arch_path = os.path.join(batch_dir, arch)
            
            process = await asyncio.create_subprocess_exec(
                "./7zz", "x", arch_path, f"-o{extract_dir}", "-y",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            while True:
                if user_states.get(uid, {}).get("cancel"):
                    process.terminate()
                    raise CancelTask("Cancelled by user")
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue
            
            # THE FALLBACK: If 7zz failed (returncode != 0), it means the file wasn't actually an archive.
            # So we just safely move the raw downloaded file directly to the extract folder to be uploaded.
            if process.returncode != 0:
                shutil.move(arch_path, os.path.join(extract_dir, arch))

        # --- 🔥 MID-PROCESS CLEANUP ---
        try: await status_msg.edit_text("🧹 **Clearing temporary downloaded files...**\n_(Freeing up server space)_", reply_markup=CANCEL_KB)
        except: pass
        shutil.rmtree(batch_dir, ignore_errors=True)

        # --- DEEP EXTRACTION LOGIC ---
        nested_archives = []
        for root, _, files in os.walk(extract_dir):
            for file in files:
                if file.endswith((".zip", ".rar", ".7z", ".tar")):
                    nested_archives.append(os.path.join(root, file))
                    
        if nested_archives:
            try: await status_msg.edit_text("🗜️ **Nested Archive Detected!**\n_(Performing deep extraction...)_", reply_markup=CANCEL_KB)
            except: pass
            for nested in nested_archives:
                process = await asyncio.create_subprocess_exec(
                    "./7zz", "x", nested, f"-o{os.path.dirname(nested)}", "-y",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                await process.wait()
                try: os.remove(nested) 
                except: pass

        extracted_files = []
        for root, _, files in os.walk(extract_dir):
            for file in files:
                extracted_files.append(os.path.join(root, file))
        
        if not extracted_files:
            raise Exception("No files were found after extraction.")
        
        # Phase 3: Pause and ask user what to do with the extracted files
        user_states[uid]["extract_dir"] = extract_dir
        user_states[uid]["target_folder_id"] = folder_id
        user_states[uid]["destination"] = destination
        user_states[uid]["batch_folder_name"] = folder_name if folder_name else "Extracted_Link"
        
        kb = [
            [InlineKeyboardButton("📤 Upload Files Separately", callback_data="batch_up_sep")],
            [InlineKeyboardButton("🗜️ Zip / Merge into One File", callback_data="batch_up_zip")],
            [InlineKeyboardButton("❌ Cancel & Cleanup", callback_data="batch_up_cancel")]
        ]
        
        text = (
            f"✅ **Extraction Complete!**\n"
            f"📦 Found **{len(extracted_files)}** file(s) inside.\n\n"
            f"**How would you like to upload them?**"
        )
        await status_msg.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
        success = True
        
    except CancelTask:
        try: await status_msg.edit_text("🛑 **Extraction Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ **Extraction Error:** {str(e)}")
        except MessageNotModified: pass
    finally:
        shutil.rmtree(batch_dir, ignore_errors=True)
        if os.path.exists(temp_cookie_path):
            try: os.remove(temp_cookie_path)
            except: pass
        if not success:
            shutil.rmtree(extract_dir, ignore_errors=True)


# --- SECOND HALF OF BATCH ENGINE (THE UPLOADER) ---
async def execute_batch_upload(client, status_msg, uid, mode):
    state = user_states.get(uid, {})
    extract_dir = state.get("extract_dir")
    folder_id = state.get("target_folder_id")
    destination = state.get("destination", "drive")
    folder_name = state.get("batch_folder_name", "Batch_Upload")
    chat_id = state.get("chat_id")
    zip_path = None

    if not extract_dir or not os.path.exists(extract_dir):
        try: await status_msg.edit_text("❌ Error: Extracted files lost or session expired.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except: pass
        return

    try:
        extracted_files = []
        for root, _, files in os.walk(extract_dir):
            for file in files:
                extracted_files.append(os.path.join(root, file))

        drive_service = get_drive_service() if destination in ["drive", "both"] else None
        target_folder = folder_id
        if not target_folder and drive_service:
            target_folder = get_or_create_folder(drive_service, folder_name)

        uploaded_count = 0
        
        if mode == "zip":
            zip_name = f"{folder_name.replace(' ', '_')}.zip"
            zip_path = f"./{zip_name}"
            try: await status_msg.edit_text("🗜️ **Zipping extracted files together...**", reply_markup=CANCEL_KB)
            except: pass

            process = await asyncio.create_subprocess_exec(
                "zip", "-r", "-0", os.path.abspath(zip_path), ".",
                cwd=extract_dir,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            while True:
                if user_states.get(uid, {}).get("cancel"):
                    process.terminate()
                    raise CancelTask("Cancelled by user")
                try:
                    await asyncio.wait_for(process.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue

            files_to_upload = [zip_path]
        else:
            files_to_upload = extracted_files

        total_files = len(files_to_upload)

        for i, file_path in enumerate(files_to_upload):
            if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
            base_name = os.path.basename(file_path)

            drive_link = ""
            if destination in ["drive", "both"]:
                file_metadata = {'name': base_name, 'parents': [target_folder]}
                media_body = MediaFileUpload(file_path, resumable=True, chunksize=1024*1024*5)
                request = drive_service.files().create(body=file_metadata, media_body=media_body, supportsAllDrives=True)

                start_t = time.time()
                response = None
                total_size = os.path.getsize(file_path)
                while response is None:
                    if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
                    status, response = request.next_chunk()
                    if status:
                        await progress_callback(status.resumable_progress, total_size, status_msg, start_t, f"Uploading File {i+1}/{total_files} to Drive", uid)

                file_id = response.get('id')
                set_public_permissions(drive_service, file_id)
                drive_link = f"https://drive.google.com/uc?export=download&id={file_id}"

            if destination in ["tg", "both"]:
                try: await status_msg.edit_text(f"📤 **Uploading File {i+1}/{total_files} to Telegram...**", reply_markup=CANCEL_KB)
                except: pass
                sent_msg = await client.send_document(uid, document=file_path, caption=f"☁️ `{base_name}`", progress=progress_callback, progress_args=(status_msg, time.time(), f"Uploading File {i+1}/{total_files} to Telegram", uid))

            uploaded_count += 1

        try: await status_msg.delete()
        except: pass

        success_text = f"✅ **Batch Upload Complete!**\n📁 Saved to: `{folder_name}`\n📦 Total Uploaded: **{uploaded_count}** file(s)."
        
        await client.send_message(uid, success_text)
        if chat_id and str(chat_id).startswith("-") and str(chat_id) != str(uid) and is_group_on(chat_id):
            await client.send_message(chat_id, f"📥 **Batch Processing Completed!**\n" + success_text)

    except CancelTask:
        try: await status_msg.edit_text("🛑 **Upload Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ **Upload Error:** {str(e)}")
        except MessageNotModified: pass
    finally:
        shutil.rmtree(extract_dir, ignore_errors=True)
        if zip_path and os.path.exists(zip_path):
            try: os.remove(zip_path)
            except: pass
        user_states.pop(uid, None)


# --- TEXT COMMAND & NAMING HANDLER ---
@app.on_message(filters.text & is_authorized)
async def text_handler(client, message):
    uid = message.from_user.id
    state = user_states.get(uid, {})
    
    if message.chat.id < 0:
        register_group_if_new(message.chat.id, message.chat.title)
        
    if state.get("action") == "waiting_new_platform_name":
        platform = message.text.strip().lower()
        save_cookies_to_firebase("", platform) 
        user_states[uid] = {"action": "waiting_cookie_file", "platform": platform}
        await message.reply_text(f"📝 **New Platform Added: {platform.capitalize()}**\nPlease **UPLOAD** your `cookies.txt` file as a document here (Do not paste text!):")
        return

    if state.get("action") == "waiting_cookie_file":
        await message.reply_text("⚠️ **Format Warning!**\nPlease do not paste the text directly. Telegram breaks the formatting. \n\nPlease **UPLOAD the `cookies.txt` file** as a document instead.")
        return
        
    if state.get("action") == "waiting_extract_input":
        url = message.text.strip()
        user_states[uid]["url_to_extract"] = url
        user_states[uid]["action"] = "waiting_extract_link_folder"
        kb = [
            [InlineKeyboardButton("📁 Sigma 3.0", callback_data="folder_Sigma 3.0 Course Backup")],
            [InlineKeyboardButton("🎬 Movies", callback_data="folder_movie")],
            [InlineKeyboardButton("📁 Testing", callback_data="folder_testing-random")],
            [InlineKeyboardButton("➕ Create New Folder", callback_data="folder_new")],
            [InlineKeyboardButton("🔗 Upload via Folder Link", callback_data="folder_link")]
        ]
        await message.reply_text("📂 **Where should I upload the extracted files?**", reply_markup=InlineKeyboardMarkup(kb))
        return
    
    if state.get("action") == "waiting_for_url":
        url = message.text.strip()
        user_states[uid]["url"] = url
        user_states[uid]["action"] = "waiting_link_name"
        await message.reply_text("🔗 **Valid link detected!**\n\n📝 What should I name this file? (e.g., `Movie_2025.mp4` or `Windows.iso`)")
        return

    if state.get("action") == "waiting_link_name":
        custom_name = message.text.strip()
        
        extension = custom_name.split('.')[-1] if '.' in custom_name else ""
        if not extension or " " in extension or len(extension) > 5 or not extension.isalnum():
            custom_name += ".mp4"
            
        user_states[uid]["name"] = custom_name
        dest = state.get("destination", "drive")
        chat_id = state.get("chat_id", uid) 
        
        if dest == "tg":
            url = state.get("url")
            user_states.pop(uid, None)
            msg = await message.reply(f"⏳ Initiating pipeline to save `{custom_name}` directly to Telegram...", reply_markup=CANCEL_KB)
            
            if url.lower().startswith("magnet:"):
                await execute_magnet_download(client, msg, uid, url, custom_name, destination="tg", chat_id=chat_id)
            else:
                await execute_ytdlp_download(client, msg, uid, url, custom_name, destination="tg", chat_id=chat_id)
            return
            
        user_states[uid]["action"] = "waiting_folder_selection"
        kb = [
            [InlineKeyboardButton("📁 Sigma 3.0", callback_data="folder_Sigma 3.0 Course Backup")],
            [InlineKeyboardButton("🎬 Movies", callback_data="folder_movie")],
            [InlineKeyboardButton("📁 Testing", callback_data="folder_testing-random")],
            [InlineKeyboardButton("➕ Create New Folder", callback_data="folder_new")],
            [InlineKeyboardButton("🔗 Upload via Folder Link", callback_data="folder_link")]
        ]
        await message.reply_text("📂 **Where should I upload this?**", reply_markup=InlineKeyboardMarkup(kb))
        return

    if state.get("action") == "waiting_new_folder_name":
        folder_name = message.text.strip()
        dest = state.get("destination", "drive")
        chat_id = state.get("chat_id", uid)
        
        if "batch_msgs" in state:
            batch_msgs = state["batch_msgs"]
            user_states.pop(uid, None)
            msg = await message.reply(f"⏳ Initiating batch extraction to folder `{folder_name}`...", reply_markup=CANCEL_KB)
            await execute_batch_extraction(client, msg, uid, batch_msgs, folder_name=folder_name, destination=dest, chat_id=chat_id)
            return
            
        elif "url_to_extract" in state:
            url = state["url_to_extract"]
            user_states.pop(uid, None)
            msg = await message.reply(f"⏳ Initiating Download & Extraction to `{folder_name}`...", reply_markup=CANCEL_KB)
            await execute_link_extraction(client, msg, uid, url, folder_name=folder_name, destination=dest, chat_id=chat_id)
            return
            
        url = state.get("url")
        file_name = state.get("name")
        user_states.pop(uid, None)
        
        msg = await message.reply(f"⏳ Initiating pipeline to save `{file_name}` in folder `{folder_name}`...", reply_markup=CANCEL_KB)
        if url.lower().startswith("magnet:"):
            await execute_magnet_download(client, msg, uid, url, file_name, folder_name=folder_name, destination=dest, chat_id=chat_id)
        else:
            await execute_ytdlp_download(client, msg, uid, url, file_name, folder_name=folder_name, destination=dest, chat_id=chat_id)
        return

    if state.get("action") == "waiting_folder_link":
        folder_link = message.text.strip()
        match = re.search(r'[-\w]{25,}', folder_link)
        if not match:
            await message.reply_text("❌ Could not find a valid Folder ID. Try again.")
            return
            
        target_folder_id = match.group(0)
        dest = state.get("destination", "drive")
        chat_id = state.get("chat_id", uid)
        
        if "batch_msgs" in state:
            batch_msgs = state["batch_msgs"]
            user_states.pop(uid, None)
            msg = await message.reply(f"⏳ Initiating batch extraction via Drive Link...", reply_markup=CANCEL_KB)
            await execute_batch_extraction(client, msg, uid, batch_msgs, folder_id=target_folder_id, destination=dest, chat_id=chat_id)
            return
            
        elif "url_to_extract" in state:
            url = state["url_to_extract"]
            user_states.pop(uid, None)
            msg = await message.reply(f"⏳ Initiating Download & Extraction via Link...", reply_markup=CANCEL_KB)
            await execute_link_extraction(client, msg, uid, url, folder_id=target_folder_id, destination=dest, chat_id=chat_id)
            return

        url = state.get("url")
        file_name = state.get("name")
        user_states.pop(uid, None)
        
        msg = await message.reply(f"⏳ Initiating pipeline to save `{file_name}` via Drive Link...", reply_markup=CANCEL_KB)
        if url.lower().startswith("magnet:"):
            await execute_magnet_download(client, msg, uid, url, file_name, folder_id=target_folder_id, destination=dest, chat_id=chat_id)
        else:
            await execute_ytdlp_download(client, msg, uid, url, file_name, folder_id=target_folder_id, destination=dest, chat_id=chat_id)
        return

    if state.get("action") == "waiting_name":
        custom_name = message.text
        chat_id = state.get("chat_id", uid)
        msg = await message.reply("⏳ Initiating...", reply_markup=CANCEL_KB)
        await process_upload(client, msg, uid, custom_name, chat_id)
        
    elif state.get("action") == "waiting_search":
        search_term = message.text.strip()
        user_states.pop(uid, None)
        msg = await message.reply("🔎 **Searching...**")
        await execute_text_search(msg, search_term)

    elif state.get("action") == "adding_friend" and uid == ADMIN_ID:
        new_id = message.text.strip()
        if not new_id.isdigit():
            await message.reply_text("❌ **Invalid ID.** Telegram IDs are numbers only. Try again:")
            return
        add_authorized_user(new_id)
        user_states.pop(uid, None)
        # Try to fetch user info for confirmation
        try:
            user_info = await client.get_users(int(new_id))
            name = user_info.first_name or ""
            if user_info.last_name: name += f" {user_info.last_name}"
            uname = f" (@{user_info.username})" if user_info.username else ""
            display = f"{name}{uname}"
        except:
            display = new_id
        kb = [[InlineKeyboardButton("👥 View All Users", callback_data="admin_users"), InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]
        await message.reply_text(f"✅ **User Added!**\n\n👤 **{display}**\nID: `{new_id}`\n\n_Permanently saved to Firebase._", reply_markup=InlineKeyboardMarkup(kb))


# --- STANDARD MEDIA HANDLERS (Direct File Uploads & Cookies) ---
@app.on_message((filters.video | filters.document) & is_authorized)
async def file_handler(client, message):
    uid = message.from_user.id
    state = user_states.get(uid, {})
    
    if state.get("action") in ["waiting_extract_input", "batch_collect"]:
        if state.get("action") == "waiting_extract_input":
            user_states[uid]["action"] = "batch_collect"
            user_states[uid]["batch_msgs"] = []
            
        user_states[uid]["batch_msgs"].append(message.id)
        kb = [
            [InlineKeyboardButton("✅ All Done - Select Folder", callback_data="batch_done")],
            [InlineKeyboardButton("❌ Cancel / Clear Batch", callback_data="batch_cancel")]
        ]
        try:
            if "batch_status_msg" in user_states[uid]:
                await client.delete_messages(uid, user_states[uid]["batch_status_msg"])
            msg = await message.reply_text(f"📦 **Extraction Mode Active**\nCollected **{len(user_states[uid]['batch_msgs'])}** files.\n_Send more files, or click Done to extract._", reply_markup=InlineKeyboardMarkup(kb))
            user_states[uid]["batch_status_msg"] = msg.id
        except: pass
        return
    
    if state.get("action") == "waiting_cookie_file" and message.document:
        platform = state.get("platform")
        status_msg = await message.reply_text("⏳ Processing cookie file...")
        
        file_path = await message.download()
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                cookie_text = f.read()
            save_cookies_to_firebase(cookie_text, platform)
            await status_msg.edit_text(f"✅ **Success!**\nThe `{platform.capitalize()}` cookies file has been securely saved to Firebase without losing formatting.")
        except Exception as e:
            await status_msg.edit_text(f"❌ Error reading file: {e}")
        finally:
            if os.path.exists(file_path):
                os.remove(file_path)
            user_states.pop(uid, None)
        return

    chat_id = message.chat.id
    if chat_id < 0: register_group_if_new(chat_id, message.chat.title)
        
    user_states[uid] = {"msg_id": message.id, "chat_id": chat_id}
    
    kb = [
        [InlineKeyboardButton("🔗 1. Get Stream Link Only", callback_data="act_stream")],
        [InlineKeyboardButton("☁️ 2. Direct Drive Upload", callback_data="act_upload")],
        [InlineKeyboardButton("🔥 3. Both (Stream + Upload)", callback_data="act_both")]
    ]
    await message.reply_text("📂 **File Detected!**\nWhat would you like to do?", reply_markup=InlineKeyboardMarkup(kb))

@app.on_callback_query()
async def cb_handler(client, query):
    data = query.data
    uid = query.from_user.id
    chat_id = query.message.chat.id

    if str(uid) not in AUTHORIZED_USERS:
        return await query.answer("Unauthorized.", show_alert=True)
        
    if data == "start_unzip":
        if chat_id < 0: register_group_if_new(chat_id, query.message.chat.title)
        user_states[uid] = {"action": "waiting_extract_input", "chat_id": chat_id}
        try: await query.message.edit_text("🔗 **Paste a direct link to an archive, OR forward your zip/split files here.**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
        return

    if data == "batch_up_sep":
        user_states[uid]["cancel"] = False
        await query.message.edit_text("⏳ **Preparing to upload files separately...**", reply_markup=CANCEL_KB)
        asyncio.create_task(execute_batch_upload(client, query.message, uid, mode="separate"))
        return

    elif data == "batch_up_zip":
        user_states[uid]["cancel"] = False
        await query.message.edit_text("⏳ **Preparing to zip and upload as one file...**", reply_markup=CANCEL_KB)
        asyncio.create_task(execute_batch_upload(client, query.message, uid, mode="zip"))
        return

    elif data == "batch_up_cancel":
        state = user_states.pop(uid, {})
        if "extract_dir" in state and os.path.exists(state["extract_dir"]):
            shutil.rmtree(state["extract_dir"], ignore_errors=True)
        try: await query.message.edit_text("🛑 **Upload Cancelled & Cleaned Up.**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
        return

    if data == "start_download_link":
        if chat_id < 0: register_group_if_new(chat_id, query.message.chat.title)
        kb = [
            [InlineKeyboardButton("☁️ Upload to Google Drive", callback_data="link_dest_drive")],
            [InlineKeyboardButton("✈️ Upload to Telegram", callback_data="link_dest_tg")]
        ]
        try: await query.message.edit_text("🔗 **Download from Link:**\nWhere do you want to upload this?", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass
        return
        
    if data.startswith("link_dest_"):
        destination = data.split("_")[2]
        user_states[uid] = {"action": "waiting_for_url", "destination": destination, "chat_id": chat_id}
        try: await query.message.edit_text(f"🔗 **Please paste the video/magnet link:**\n_(Destination: {'Google Drive' if destination == 'drive' else 'Telegram'})_")
        except MessageNotModified: pass
        return

    if data in ["tg_upload_yes", "tg_upload_no"]:
        if uid in user_states: user_states[uid]["tg_upload_decision"] = data.split("_")[2]
        await query.answer("Choice recorded!")
        return

    if data.startswith("folder_"):
        if uid not in user_states:
            return await query.answer("Session expired. Start over.", show_alert=True)
            
        folder_choice = data.split("_", 1)[1]
        
        if folder_choice == "new":
            user_states[uid]["action"] = "waiting_new_folder_name"
            try: await query.message.edit_text("📝 **Type the name for the new folder:**")
            except MessageNotModified: pass
        elif folder_choice == "link":
            user_states[uid]["action"] = "waiting_folder_link"
            try: await query.message.edit_text("🔗 **Paste the Google Drive Folder Link:**")
            except MessageNotModified: pass
        else:
            action = user_states[uid].get("action")
            dest = user_states[uid].get("destination", "drive")
            origin_chat_id = user_states[uid].get("chat_id", uid)
            
            if action == "waiting_batch_folder":
                batch_msgs = user_states[uid].get("batch_msgs", [])
                user_states.pop(uid, None)
                try: await query.message.edit_text(f"⏳ Initiating Batch Extraction to `{folder_choice}`...", reply_markup=CANCEL_KB)
                except MessageNotModified: pass
                await execute_batch_extraction(client, query.message, uid, batch_msgs, folder_name=folder_choice, destination=dest, chat_id=origin_chat_id)
                return
                
            elif action == "waiting_extract_link_folder":
                url = user_states[uid].get("url_to_extract")
                user_states.pop(uid, None)
                try: await query.message.edit_text(f"⏳ Initiating Download & Extraction...", reply_markup=CANCEL_KB)
                except MessageNotModified: pass
                await execute_link_extraction(client, query.message, uid, url, folder_name=folder_choice, destination=dest, chat_id=origin_chat_id)
                return
            
            url = user_states[uid].get("url")
            file_name = user_states[uid].get("name")
            user_states.pop(uid, None)
            
            if url:
                try: await query.message.edit_text(f"⏳ Initiating pipeline to save `{file_name}` in `{folder_choice}`...", reply_markup=CANCEL_KB)
                except MessageNotModified: pass
                
                if url.lower().startswith("magnet:"):
                    await execute_magnet_download(client, query.message, uid, url, file_name, folder_name=folder_choice, destination=dest, chat_id=origin_chat_id)
                else:
                    await execute_ytdlp_download(client, query.message, uid, url, file_name, folder_name=folder_choice, destination=dest, chat_id=origin_chat_id)
        return

    if data == "admin_panel" and uid == ADMIN_ID:
        hours = server_config["expire_hours"]
        kb = [
            [InlineKeyboardButton("🏢 Group Management", callback_data="admin_groups")],
            [InlineKeyboardButton("🍪 Manage Cookies", callback_data="admin_cookies")],
            [InlineKeyboardButton("👥 Manage Users", callback_data="admin_users")],
            [InlineKeyboardButton("⏳ Set Link Expiry", callback_data="admin_expiry")],
            [InlineKeyboardButton("🛑 Revoke All Links", callback_data="admin_revoke")],
            [InlineKeyboardButton("⬅️ Main Menu", callback_data="start_menu")]
        ]
        text = (
            "⚙️ **Admin Control Panel**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🛡️ **Security Settings:**\n"
            f"  • ⏳ Link Expiry: **{hours} Hours**\n"
            f"  • 👥 Authorized Users: **{len(AUTHORIZED_USERS)}**\n"
            f"  • 💾 Database: **{'☁️ Firebase' if db else '📂 Local Storage'}**"
        )
        try: await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data == "admin_groups" and uid == ADMIN_ID:
        groups = get_all_groups()
        kb = []
        for g in groups[:30]: 
            status_icon = "🟢 ON" if g.get('status') == 'ON' else "🔴 OFF"
            kb.append([InlineKeyboardButton(f"[{status_icon}] {g.get('name')}", callback_data=f"togglegroup_{g['id']}")])
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        try: await query.message.edit_text("🏢 **Group Routing Management**\nTap a group to toggle sending success messages there:", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data.startswith("togglegroup_") and uid == ADMIN_ID:
        group_id = data.split("_")[1]
        toggle_group(group_id)
        # Refresh group list inline (avoids fragile mock-object recursion)
        groups = get_all_groups()
        kb = []
        for g in groups[:30]:
            status_icon = "🟢 ON" if g.get('status') == 'ON' else "🔴 OFF"
            kb.append([InlineKeyboardButton(f"[{status_icon}] {g.get('name')}", callback_data=f"togglegroup_{g['id']}")])  
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        try: await query.message.edit_text("🏢 **Group Routing Management**\nTap a group to toggle sending success messages there:", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data == "admin_cookies" and uid == ADMIN_ID:
        platforms = get_all_cookie_platforms()
        kb = []
        for p in platforms:
            kb.append([InlineKeyboardButton(f"🍪 Edit {p.capitalize()}", callback_data=f"update_cookies_{p}")])
        kb.append([InlineKeyboardButton("➕ Add New Platform", callback_data="add_cookie_platform")])
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        try: await query.message.edit_text("🍪 **Cookie Management**\nSelect a platform to update its cookies, or add a new one:", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data == "add_cookie_platform" and uid == ADMIN_ID:
        user_states[uid] = {"action": "waiting_new_platform_name"}
        try: await query.message.edit_text("🌐 **Type the name of the new platform** (e.g., `instagram`, `tiktok`, `twitter`):")
        except MessageNotModified: pass

    elif data.startswith("update_cookies_") and uid == ADMIN_ID:
        platform = data.split("_", 2)[2]
        user_states[uid] = {"action": "waiting_cookie_file", "platform": platform}
        try: await query.message.edit_text(f"📁 **Update {platform.capitalize()}**\nPlease **UPLOAD** your `cookies.txt` file as a document here (Do not paste text!):")
        except MessageNotModified: pass

    elif data == "admin_expiry" and uid == ADMIN_ID:
        kb = [
            [InlineKeyboardButton("1 Hour", callback_data="set_exp_1"), InlineKeyboardButton("6 Hours", callback_data="set_exp_6")],
            [InlineKeyboardButton("12 Hours", callback_data="set_exp_12"), InlineKeyboardButton("24 Hours", callback_data="set_exp_24")],
            [InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")]
        ]
        try: await query.message.edit_text("⏳ **Select new auto-expiry time:**", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data.startswith("set_exp_") and uid == ADMIN_ID:
        hours = int(data.split("_")[2])
        server_config["expire_hours"] = hours
        save_config(server_config)
        await query.answer(f"✅ Expiry updated to {hours} hours!", show_alert=True)
        # Refresh admin panel inline (avoids fragile mock-object recursion)
        kb = [
            [InlineKeyboardButton("🏢 Group Management", callback_data="admin_groups")],
            [InlineKeyboardButton("🍪 Manage Cookies", callback_data="admin_cookies")],
            [InlineKeyboardButton("👥 Manage Users", callback_data="admin_users")],
            [InlineKeyboardButton("⏳ Set Link Expiry", callback_data="admin_expiry")],
            [InlineKeyboardButton("🛑 Revoke All Links", callback_data="admin_revoke")],
            [InlineKeyboardButton("⬅️ Main Menu", callback_data="start_menu")]
        ]
        text = (
            "⚙️ **Admin Control Panel**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "🛡️ **Security Settings:**\n"
            f"  • ⏳ Link Expiry: **{hours} Hours**\n"
            f"  • 👥 Authorized Users: **{len(AUTHORIZED_USERS)}**\n"
            f"  • 💾 Database: **{'☁️ Firebase' if db else '📂 Local Storage'}**"
        )
        try: await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data == "admin_revoke" and uid == ADMIN_ID:
        server_config["secret_salt"] = secrets.token_hex(16)
        save_config(server_config)
        kb = [[InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")]]
        try: await query.message.edit_text("🛑 **KILL SWITCH ACTIVATED**\nAll previous links are dead.", reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

    elif data == "admin_users" and uid == ADMIN_ID:
        await query.answer("🔄 Loading users...", show_alert=False)
        user_lines = []
        remove_btns = []
        for u_id in sorted(AUTHORIZED_USERS):
            is_admin = str(u_id) == str(ADMIN_ID)
            # Fetch user info from Telegram
            try:
                user_info = await client.get_users(int(u_id))
                name = user_info.first_name or ""
                if user_info.last_name: name += f" {user_info.last_name}"
                uname = f"@{user_info.username}" if user_info.username else ""
                display = f"{name} ({uname})" if uname else name
                if not display.strip(): display = str(u_id)
            except:
                display = str(u_id)
            if is_admin:
                user_lines.append(f"👑 **{display}**\n     `{u_id}` • Admin")
            else:
                user_lines.append(f"👤 **{display}**\n     `{u_id}`")
                remove_btns.append([InlineKeyboardButton(f"❌ Remove {display[:20]}", callback_data=f"removeuser_{u_id}")])
        
        kb = remove_btns
        kb.append([InlineKeyboardButton("➕ Add New User", callback_data="admin_add")])
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        user_list_text = "\n\n".join(user_lines)
        try: await query.message.edit_text(
            f"👥 **User Management**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{user_list_text}\n\n"
            f"Total: **{len(AUTHORIZED_USERS)}** user(s)",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        except MessageNotModified: pass

    elif data.startswith("removeuser_") and uid == ADMIN_ID:
        remove_id = data.split("_", 1)[1]
        success = remove_authorized_user(remove_id)
        if success:
            await query.answer(f"✅ User {remove_id} removed!", show_alert=True)
        else:
            await query.answer("❌ Cannot remove the admin!", show_alert=True)
        # Refresh — re-fetch user info
        user_lines = []
        remove_btns = []
        for u_id in sorted(AUTHORIZED_USERS):
            is_admin = str(u_id) == str(ADMIN_ID)
            try:
                user_info = await client.get_users(int(u_id))
                name = user_info.first_name or ""
                if user_info.last_name: name += f" {user_info.last_name}"
                uname = f"@{user_info.username}" if user_info.username else ""
                display = f"{name} ({uname})" if uname else name
                if not display.strip(): display = str(u_id)
            except:
                display = str(u_id)
            if is_admin:
                user_lines.append(f"👑 **{display}**\n     `{u_id}` • Admin")
            else:
                user_lines.append(f"👤 **{display}**\n     `{u_id}`")
                remove_btns.append([InlineKeyboardButton(f"❌ Remove {display[:20]}", callback_data=f"removeuser_{u_id}")])
        
        kb = remove_btns
        kb.append([InlineKeyboardButton("➕ Add New User", callback_data="admin_add")])
        kb.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        user_list_text = "\n\n".join(user_lines)
        try: await query.message.edit_text(
            f"👥 **User Management**\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"{user_list_text}\n\n"
            f"Total: **{len(AUTHORIZED_USERS)}** user(s)",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        except MessageNotModified: pass

    elif data == "noop":
        await query.answer()
        return

    elif data == "admin_add" and uid == ADMIN_ID:
        user_states[uid] = {"action": "adding_friend"}
        try: await query.message.edit_text("👤 **Send the Telegram ID** of the friend to authorize:\n\n_You can find someone's ID by sending them to @userinfobot_")
        except MessageNotModified: pass

    elif data == "cancel_task":
        if uid in user_states: user_states[uid]["cancel"] = True
        await query.answer("🛑 Cancelling...", show_alert=True)
        return
        
    elif data == "batch_done":
        user_states[uid]["action"] = "waiting_batch_folder"
        kb = [
            [InlineKeyboardButton("📁 Sigma 3.0", callback_data="folder_Sigma 3.0 Course Backup")],
            [InlineKeyboardButton("🎬 Movies", callback_data="folder_movie")],
            [InlineKeyboardButton("📁 Testing", callback_data="folder_testing-random")],
            [InlineKeyboardButton("➕ Create New Folder", callback_data="folder_new")],
            [InlineKeyboardButton("🔗 Upload via Folder Link", callback_data="folder_link")]
        ]
        await query.message.edit_text("📂 **Where should I upload the extracted files?**", reply_markup=InlineKeyboardMarkup(kb))
        return

    elif data == "batch_cancel":
        user_states.pop(uid, None)
        try: 
            await query.message.edit_text("🛑 **Process Cancelled.**\nAll collected files have been cleared from memory.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
        return

    elif data.startswith("act_"):
        mode = data.split("_")[1]
        if uid not in user_states or "msg_id" not in user_states[uid]:
            return await query.answer("Session expired.", show_alert=True)
            
        user_states[uid]["mode"] = mode
        if mode == "stream":
            msg_id = user_states[uid]["msg_id"]
            tg_stream_link = get_secure_stream_link(uid, msg_id)
            try: await query.message.edit_text(f"🔗 **Stream Link:**\n`{tg_stream_link}`\n_Expires in {server_config['expire_hours']} hours._")
            except MessageNotModified: pass
            user_states.pop(uid, None)
        else:
            if mode == "both":
                msg_id = user_states[uid]["msg_id"]
                tg_stream_link = get_secure_stream_link(uid, msg_id)
                await client.send_message(uid, f"🔗 **Stream Link:**\n`{tg_stream_link}`")
            kb = [[InlineKeyboardButton("✅ Original Name", callback_data="upload_orig")], [InlineKeyboardButton("✏️ Custom Name", callback_data="upload_custom")]]
            try: await query.message.edit_text("📝 **Name this file on Drive:**", reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass

    elif data == "speedtest":
        try: await query.message.edit_text("⏳ **Running Fast.com Speedtest...**")
        except MessageNotModified: pass
        try:
            from fastdotcom import fast_com
            loop = asyncio.get_event_loop()
            speed = await loop.run_in_executor(None, fast_com)
            kb = [[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]
            try: await query.message.edit_text(f"🚀 **Fast.com Speed:**\n⬇️ {speed} Mbps\n\n_(Note: Fast.com bypasses Ookla cloud blocks!)_", reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass
        except ImportError:
            try: await query.message.edit_text("❌ `fastdotcom` package is missing. Please add it to requirements.txt.")
            except MessageNotModified: pass
        except Exception as e:
            try: await query.message.edit_text(f"❌ Failed: {str(e)}")
            except MessageNotModified: pass

    elif data == "check_storage":
        try:
            total, used, free = shutil.disk_usage("/")
            text = (
                "💾 **Server Storage Status (Render Free Tier)**\n\n"
                f"🗄️ **Total Space:** `{get_readable_size(total)}`\n"
                f"⚠️ **Used Space:** `{get_readable_size(used)}`\n"
                f"✅ **Free Space:** `{get_readable_size(free)}`\n\n"
                "_(Note: This is temporary ephemeral storage. Restarting the server wipes it clean.)_"
            )
            kb = [
                [InlineKeyboardButton("🧹 Clear Temp Files", callback_data="clear_temp")],
                [InlineKeyboardButton("⬅️ Back to Menu", callback_data="start_menu")]
            ]
            try: await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass
        except Exception as e:
            try: await query.message.edit_text(f"❌ Error checking storage: {e}")
            except MessageNotModified: pass

    elif data == "clear_temp":
        try:
            await query.message.edit_text("🧹 **Cleaning up temp files...**")
            freed_space = 0
            
            for item in os.listdir("."):
                if (item.startswith("torrent_") or item.startswith("batch_dl_") or item.startswith("extract_")) and os.path.isdir(item):
                    size = sum(os.path.getsize(os.path.join(dirpath, f)) for dirpath, _, filenames in os.walk(item) for f in filenames)
                    freed_space += size
                    shutil.rmtree(item, ignore_errors=True)
                
                elif item.endswith((".zip", ".rar", ".7z", ".part", ".ytdl", ".mp4", ".mkv", ".avi", ".iso", ".tar")):
                    try:
                        freed_space += os.path.getsize(item)
                        os.remove(item)
                    except: pass
            
            kb = [[InlineKeyboardButton("⬅️ Back to Menu", callback_data="start_menu")]]
            text = f"✅ **Cleanup Complete!**\n🗑️ Freed up `{get_readable_size(freed_space)}` of server space."
            try: await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass
        except Exception as e:
            try: await query.message.edit_text(f"❌ Error during cleanup: {e}")
            except MessageNotModified: pass

    elif data == "search_input":
        user_states[uid] = {"action": "waiting_search"}
        try: await query.message.edit_text("🔎 **Type the name** to search:\n\n_Searches your entire Google Drive, case-insensitive._")
        except MessageNotModified: pass

    elif data.startswith("search_next_"):
        short_key = data.split("_", 2)[2]
        next_token = _page_tokens.get(short_key)
        search_term = _page_tokens.get(f"sq_{short_key}")
        if next_token and search_term:
            await query.answer("Loading more...", show_alert=False)
            await execute_text_search(query.message, search_term, page_token=next_token)
        else:
            await query.answer("❌ Session expired. Search again.", show_alert=True)

    elif data.startswith("upload_"):
        if uid not in user_states or "msg_id" not in user_states[uid]:
            return await query.answer("Session expired.", show_alert=True)
            
        origin_chat_id = user_states[uid].get("chat_id", uid)
        if data == "upload_orig":
            await process_upload(client, query.message, uid, None, origin_chat_id)
        elif data == "upload_custom":
            user_states[uid]["action"] = "waiting_name"
            try: await query.message.edit_text("📝 **Type the new name:**")
            except MessageNotModified: pass

    elif data.startswith("browse_"):
        global _page_token_counter
        page_key = data.split("_", 1)[1]
        # Lookup real token: "0" = first page, numeric key = stored token
        if page_key == "0":
            token = None
        else:
            token = _page_tokens.get(page_key)
        await query.answer("Fetching...", show_alert=False)
        try:
            service = get_drive_service()
            folder_id = get_or_create_folder(service, "movie")
            res = service.files().list(q=f"'{folder_id}' in parents and trashed=false", pageSize=6, fields="nextPageToken, files(id, name)", pageToken=token, orderBy="createdTime desc", supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            items = res.get('files', [])
            raw_next_token = res.get('nextPageToken')
            
            if not items: 
                try: return await query.message.edit_text("📁 Empty.")
                except MessageNotModified: return
                
            kb = []
            for item in items: kb.append([InlineKeyboardButton(f"🎬 {item['name'][:30]}", callback_data=f"file_{item['id']}")])  
            nav_btns = []
            if token: nav_btns.append(InlineKeyboardButton("⬅️ Back", callback_data="browse_0"))
            if raw_next_token:
                # Store long token with a short numeric key
                _page_token_counter += 1
                short_key = str(_page_token_counter)
                _page_tokens[short_key] = raw_next_token
                nav_btns.append(InlineKeyboardButton("Next ➡️", callback_data=f"browse_{short_key}"))
            if nav_btns: kb.append(nav_btns)
            kb.append([InlineKeyboardButton("🏠 Menu", callback_data="start_menu")])
            try: await query.message.edit_text("📖 **Library:**", reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass
        except Exception as e:
            try: await query.message.edit_text(f"❌ Error: {e}")
            except MessageNotModified: pass

    elif data.startswith("sfolder_"):
        folder_id = data.split("_", 1)[1]
        await query.answer("Opening folder...", show_alert=False)
        try:
            service = get_drive_service()
            folder_info = service.files().get(fileId=folder_id, fields="name", supportsAllDrives=True).execute()
            res = service.files().list(
                q=f"'{folder_id}' in parents and trashed=false",
                pageSize=15,
                fields="files(id, name, mimeType)",
                orderBy="folder,name",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()
            items = res.get('files', [])
            if not items:
                try: return await query.message.edit_text(
                    f"📁 **{folder_info['name']}**\n━━━━━━━━━━━━━━━━━━━━━━━\n\n_This folder is empty._",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Search Again", callback_data="search_input"), InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]])
                )
                except MessageNotModified: return
            kb = []
            for item in items:
                is_sub_folder = item.get('mimeType') == 'application/vnd.google-apps.folder'
                icon = "📁" if is_sub_folder else "🎬"
                cb = f"sfolder_{item['id']}" if is_sub_folder else f"file_{item['id']}"
                kb.append([InlineKeyboardButton(f"{icon} {item['name'][:35]}", callback_data=cb)])
            kb.append([InlineKeyboardButton("🔎 Search Again", callback_data="search_input"), InlineKeyboardButton("🏠 Menu", callback_data="start_menu")])
            try: await query.message.edit_text(
                f"📁 **{folder_info['name']}**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📦 **{len(items)}** item(s) inside:",
                reply_markup=InlineKeyboardMarkup(kb)
            )
            except MessageNotModified: pass
        except Exception as e:
            try: await query.message.edit_text(f"❌ Error opening folder: {e}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
            except MessageNotModified: pass

    elif data.startswith("file_"):
        file_id = data.split("_", 1)[1]
        try:
            service = get_drive_service()
            file_info = service.files().get(fileId=file_id, fields="name, size, mimeType, modifiedTime", supportsAllDrives=True).execute()
            set_public_permissions(service, file_id)
            drive_link = f"https://drive.google.com/uc?export=download&id={file_id}"
            file_size = int(file_info.get('size', 0))
            modified = file_info.get('modifiedTime', '')[:10]  # Just the date part
            kb = [
                [InlineKeyboardButton("📤 Send to Telegram", callback_data=f"tgsend_{file_id}")],
                [InlineKeyboardButton("🔎 Search", callback_data="search_input"), InlineKeyboardButton("⬅️ Browse", callback_data="browse_0")],
                [InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]
            ]
            text = (
                f"🎬 **{file_info['name']}**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"💾 **Size:** `{get_readable_size(file_size)}`\n"
                f"📅 **Modified:** `{modified}`\n\n"
                f"🔗 **Download Link:**\n`{drive_link}`"
            )
            try: await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))
            except MessageNotModified: pass
        except Exception:
            try: await query.message.edit_text("❌ **Not Found**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data="browse_0")]]))
            except MessageNotModified: pass

    elif data.startswith("tgsend_"):
        file_id = data.split("_", 1)[1]
        await send_to_telegram(client, query, file_id, chat_id)

    elif data == "start_menu":
        # Inline menu generation — fixes bug where query.message.from_user was the bot, not the user
        kb = [
            [InlineKeyboardButton("🔗 Download from Link", callback_data="start_download_link")],
            [InlineKeyboardButton("🗜️ Unzip Files / Link", callback_data="start_unzip")],
            [InlineKeyboardButton("📁 Browse Files", callback_data="browse_0"),
             InlineKeyboardButton("🔎 Search", callback_data="search_input")],
            [InlineKeyboardButton("🚀 Speedtest", callback_data="speedtest"),
             InlineKeyboardButton("💾 Storage", callback_data="check_storage")]
        ]
        if query.from_user.id == ADMIN_ID:
            kb.append([InlineKeyboardButton("⚙️ Admin Settings", callback_data="admin_panel")])
        menu_text = (
            "🎬 **Smart Media Manager**\n"
            "━━━━━━━━━━━━━━━━━━━━━━━\n"
            "Your personal cloud media toolkit.\n"
            "Download, upload, stream — all in one place.\n\n"
            "👇 **Choose an option to get started:**"
        )
        try: await query.message.edit_text(menu_text, reply_markup=InlineKeyboardMarkup(kb))
        except MessageNotModified: pass

async def execute_text_search(status_msg, search_term, page_token=None):
    global _page_token_counter
    try:
        service = get_drive_service()
        search_safe = search_term.replace("\\", "\\\\").replace("'", "\\'")
        # Search entire Drive, both files and folders, case-insensitive (Drive API default)
        query = f"name contains '{search_safe}' and trashed=false"
        res = service.files().list(
            q=query, pageSize=10,
            fields="nextPageToken, files(id, name, mimeType)",
            orderBy="folder,name",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            pageToken=page_token
        ).execute()
        items = res.get('files', [])
        # Sort locally: folders first, then alphabetically
        items.sort(key=lambda x: (0 if x.get('mimeType') == 'application/vnd.google-apps.folder' else 1, x.get('name', '').lower()))
        raw_next_token = res.get('nextPageToken')
        if not items and not page_token:
            try: return await status_msg.edit_text(
                f"❌ **No results for:** `{search_term}`\n\n_Try a shorter or different keyword._",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Search Again", callback_data="search_input"), InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]])
            )
            except MessageNotModified: return
        kb = []
        for item in items:
            is_folder = item.get('mimeType') == 'application/vnd.google-apps.folder'
            icon = "📁" if is_folder else "🎬"
            cb = f"sfolder_{item['id']}" if is_folder else f"file_{item['id']}"
            kb.append([InlineKeyboardButton(f"{icon} {item['name'][:35]}", callback_data=cb)])
        # Pagination buttons
        nav_btns = []
        if raw_next_token:
            _page_token_counter += 1
            short_key = str(_page_token_counter)
            _page_tokens[short_key] = raw_next_token
            # Store search term so we can continue the same search
            _page_tokens[f"sq_{short_key}"] = search_term
            nav_btns.append(InlineKeyboardButton("Load More ⬇️", callback_data=f"search_next_{short_key}"))
        nav_btns.append(InlineKeyboardButton("🔎 New Search", callback_data="search_input"))
        nav_btns.append(InlineKeyboardButton("🏠 Menu", callback_data="start_menu"))
        kb.append(nav_btns)
        page_label = "" if not page_token else " _(continued)_"
        try: await status_msg.edit_text(
            f"🔎 **Results for:** `{search_term}`{page_label}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"Showing **{len(items)}** result(s){' • More available ⬇️' if raw_next_token else ''}:",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ Error: {e}")
        except MessageNotModified: pass

async def process_upload(client, status_msg, uid, custom_name, chat_id):
    state = user_states.pop(uid, {})
    if "msg_id" not in state: return
    user_states[uid] = {"cancel": False}
    file_name = "download.mp4"
    temp_path = f"./{file_name}"
    
    try:
        orig_msg = await client.get_messages(uid, state["msg_id"])
        media = orig_msg.video or orig_msg.document
        file_name = custom_name or getattr(media, "file_name", file_name)
        temp_path = f"./{file_name}"
        start_t = time.time()
        
        await client.download_media(orig_msg, file_name=temp_path, progress=progress_callback, progress_args=(status_msg, start_t, "Downloading to Server", uid))
        
        try: await status_msg.edit_text("🛰 **Connecting to Drive...**", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        service = get_drive_service()
        folder_id = get_or_create_folder(service, "movie")
        file_metadata = {'name': file_name, 'parents': [folder_id]}
        media_body = MediaFileUpload(temp_path, resumable=True, chunksize=1024*1024*5)
        request = service.files().create(body=file_metadata, media_body=media_body, supportsAllDrives=True)
        
        start_t = time.time()
        response = None
        total_size = os.path.getsize(temp_path)
        
        while response is None:
            if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
            status, response = request.next_chunk()
            if status: await progress_callback(status.resumable_progress, total_size, status_msg, start_t, "Uploading to Drive", uid)
        
        file_id = response.get('id')
        set_public_permissions(service, file_id)
        drive_link = f"https://drive.google.com/uc?export=download&id={file_id}"
        tg_stream_link = get_secure_stream_link(uid, orig_msg.id)
        
        success_text = f"✅ **Saved:** `{file_name}`\n\n🚀 **Drive:** `{drive_link}`\n🔗 **Stream:** `{tg_stream_link}`"
        
        try: await client.send_message(uid, success_text)
        except: pass
        
        if chat_id and str(chat_id).startswith("-") and str(chat_id) != str(uid):
            if is_group_on(chat_id):
                await client.send_message(chat_id, f"📥 **Upload Completed!**\n" + success_text)
                
    except CancelTask:
        try: await status_msg.edit_text("🛑 **Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ Error: {e}")
        except MessageNotModified: pass
    finally:
        if os.path.exists(temp_path):
            try: os.remove(temp_path)
            except: pass

async def send_to_telegram(client, query, file_id, chat_id):
    uid = query.from_user.id
    user_states[uid] = {"cancel": False}
    try: status_msg = await query.message.edit_text("⏳ **Connecting...**", reply_markup=CANCEL_KB)
    except MessageNotModified: status_msg = query.message
    fname = "temp.mp4"
    fh = None
    
    try:
        service = get_drive_service()
        file_meta = service.files().get(fileId=file_id, fields="name, size", supportsAllDrives=True).execute()
        fname = file_meta['name']
        total_size = int(file_meta.get('size', 0))
        
        request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
        fh = io.FileIO(fname, 'wb')
        downloader = MediaIoBaseDownload(fh, request, chunksize=1024*1024*5)
        done = False
        start_t = time.time()
        
        while done is False:
            if user_states.get(uid, {}).get("cancel"): raise CancelTask("Cancelled")
            status, done = downloader.next_chunk()
            if status: await progress_callback(int(status.progress() * total_size), total_size, status_msg, start_t, "Downloading from Cloud", uid)
        fh.close()
        
        try: await status_msg.edit_text("📤 **Uploading...**", reply_markup=CANCEL_KB)
        except MessageNotModified: pass
        
        await client.send_video(uid, video=fname, caption=f"☁️ `{fname}`", progress=progress_callback, progress_args=(status_msg, time.time(), "Uploading to Chat", uid))
        await status_msg.delete()
    except CancelTask:
        try: 
            if fh and not fh.closed: fh.close() 
        except: pass
        try: await status_msg.edit_text("🛑 **Cancelled!**", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Menu", callback_data="start_menu")]]))
        except MessageNotModified: pass
    except Exception as e:
        try: await status_msg.edit_text(f"❌ Error: {e}")
        except MessageNotModified: pass
    finally:
        if os.path.exists(fname):
            try: os.remove(fname)
            except: pass

# --- 6. WEB SERVER & STREAMING ---
async def get_file_chunks(client: Client, message, start: int, end: int):
    CHUNK_SIZE = 1024 * 1024
    offset = start // CHUNK_SIZE
    limit = (end // CHUNK_SIZE) - (start // CHUNK_SIZE) + 1
    first_part_cut = start % CHUNK_SIZE
    bytes_to_read = end - start + 1
    async for chunk in client.stream_media(message, limit=limit, offset=offset):
        if first_part_cut:
            chunk = chunk[first_part_cut:]
            first_part_cut = 0
        if bytes_to_read <= len(chunk):
            yield chunk[:bytes_to_read]
            break
        yield chunk
        bytes_to_read -= len(chunk)

async def handle_index(request): return web.Response(text="Smart Bot Online!")

async def handle_stream(request):
    chat_id = request.match_info['chat_id']
    message_id = request.match_info['message_id']
    exp, sig = request.query.get("exp"), request.query.get("sig")
    
    if not exp or not sig or int(time.time()) > int(exp):
        return web.Response(status=403, text="⛔ Denied or Expired.")
        
    expected_sig = hmac.new(server_config["secret_salt"].encode(), f"{chat_id}_{message_id}_{exp}".encode(), hashlib.sha256).hexdigest()[:16]
    if sig != expected_sig: return web.Response(status=403, text="☠️ Invalid signature.")
    
    try:
        message = await app.get_messages(int(chat_id), int(message_id))
        media = message.video or message.document
        file_size, start, end = media.file_size, 0, media.file_size - 1
        range_header = request.headers.get("Range")
        if range_header:
            match = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if match:
                start = int(match.group(1))
                if match.group(2): end = int(match.group(2))
        
        response = web.StreamResponse(status=206 if range_header else 200, headers={
            "Content-Type": getattr(media, "mime_type", "video/mp4"),
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(end - start + 1),
            "Content-Disposition": 'inline; filename="stream.mp4"'
        })
        await response.prepare(request)
        try:
            async for chunk in get_file_chunks(app, message, start, end): await response.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError): pass
        return response
    except Exception as e: return web.Response(status=500, text=str(e))

# --- 7. MAIN RUNNER ---
async def main():
    print("Starting Smart Bot...")
    await app.start()
    print("✅ Telegram Bot Connected!")
    
    web_app = web.Application()
    web_app.router.add_get('/', handle_index)
    web_app.router.add_get('/stream/{chat_id}/{message_id}', handle_stream)
    runner = web.AppRunner(web_app)
    await runner.setup()
    await web.TCPSite(runner, '0.0.0.0', PORT).start()
    print(f"✅ Web Server Started on port {PORT}")
    
    try:
        while True: await asyncio.sleep(3600)
    except asyncio.CancelledError: pass
    finally:
        await app.stop()
        await runner.cleanup()

if __name__ == "__main__":
    try: loop = asyncio.get_event_loop(); loop.run_until_complete(main())
    except KeyboardInterrupt: print("Bot manually stopped.")
