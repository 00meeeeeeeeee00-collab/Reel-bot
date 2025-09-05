# -*- coding: utf-8 -*-
import telebot
import subprocess
import os
import zipfile
import tempfile
import shutil
import requests
import re
import logging
from telebot import types
import time
from datetime import datetime, timedelta
import signal
import psutil
import sqlite3
import sys
import importlib
import traceback
import pkg_resources
from flask import Flask
import threading

# ====== Web Server ======
app = Flask('')

@app.route('/')
def home():
    return "✅ البوت شغال 24/24"

def run():
    app.run(host='0.0.0.0', port=8080)

def keep_alive():
    t = threading.Thread(target=run)
    t.start()

# ====== إعدادات البوت ======
TOKEN = '7906323097:AAGba7aEo1uNFBbobQqHji4ja-PQ7xgxj3A'   # ← بدّل بالتوكن ديالك
ADMIN_ID = 6440196035      # ← بدّل بالـ Telegram ID ديالك
YOUR_USERNAME = '@DAOUD_VIP'

bot = telebot.TeleBot(TOKEN)

# ====== إعدادات الملفات والمجلدات ======
uploaded_files_dir = os.path.abspath('uploaded_bots')
logs_dir = os.path.abspath('logs')
os.makedirs(uploaded_files_dir, exist_ok=True)
os.makedirs(logs_dir, exist_ok=True)

# ====== هياكل البيانات ======
bot_scripts = {}
stored_tokens = {}
user_subscriptions = {}  
user_files = {}  
active_users = set()  

bot_locked = False
free_mode = False  
MAX_LOG_SIZE = 4000
AUTO_INSTALL = True

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
                    handlers=[logging.FileHandler('bot.log'), logging.StreamHandler()])
logger = logging.getLogger(__name__)

# ====== دوال قاعدة البيانات ======
def init_db():
    conn = sqlite3.connect('bot_data.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS subscriptions (user_id INTEGER PRIMARY KEY, expiry TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS user_files (user_id INTEGER, file_name TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS active_users (user_id INTEGER PRIMARY KEY)''')
    conn.commit()
    conn.close()

def load_data():
    conn = sqlite3.connect('bot_data.db')
    c = conn.cursor()
    c.execute('SELECT * FROM subscriptions')
    for user_id, expiry in c.fetchall():
        user_subscriptions[user_id] = {'expiry': datetime.fromisoformat(expiry)}
    c.execute('SELECT * FROM user_files')
    for user_id, file_name in c.fetchall():
        if user_id not in user_files:
            user_files[user_id] = []
        user_files[user_id].append(file_name)
    c.execute('SELECT * FROM active_users')
    for (user_id,) in c.fetchall():
        active_users.add(user_id)
    conn.close()

# ====== دوال تثبيت المكتبات ======
def get_installed_packages():
    try:
        result = subprocess.run(['pip', 'freeze'], stdout=subprocess.PIPE, text=True)
        return {line.split('==')[0].lower() for line in result.stdout.splitlines()}
    except Exception as e:
        logger.error(f"Error getting installed packages: {e}")
        return set()

def analyze_required_libraries(script_path):
    try:
        with open(script_path, 'r', encoding='utf-8') as f:
            content = f.read()
        imports = set()
        simple_imports = re.findall(r'^\s*import\s+([^\s#]+)', content, re.MULTILINE)
        for imp in simple_imports:
            for lib in imp.split(','):
                lib_name = lib.strip().split('.')[0]
                if lib_name and not lib_name.startswith('_'):
                    imports.add(lib_name)
        from_imports = re.findall(r'^\s*from\s+([^\s.#]+)\s+import', content, re.MULTILINE)
        for imp in from_imports:
            lib_name = imp.split('.')[0].strip()
            if lib_name and not lib_name.startswith('_'):
                imports.add(lib_name)
        stdlibs = sys.stdlib_module_names
        return [lib for lib in imports if lib and lib not in stdlibs]
    except Exception as e:
        logger.error(f"Error analyzing libraries: {e}")
        return []

def install_missing_libraries(libraries, chat_id):
    installed = get_installed_packages()
    success = []
    failed = []
    for lib in libraries:
        try:
            if lib.lower() in installed:
                continue
            bot.send_message(chat_id, f"⬇️ جاري تثبيت {lib}...")
            result = subprocess.run(['pip', 'install', lib],
                                    capture_output=True, text=True, timeout=300)
            if result.returncode == 0:
                success.append(lib)
                msg = f"✅ تم تثبيت {lib} بنجاح"
                if result.stdout:
                    msg += f"\n{result.stdout[:200]}"
                bot.send_message(chat_id, msg)
            else:
                error = result.stderr or "خطأ غير معروف"
                failed.append(f"{lib} ({error[:100]})")
        except subprocess.TimeoutExpired:
            failed.append(f"{lib} (تجاوز الوقت المحدد)")
        except Exception as e:
            failed.append(f"{lib} ({str(e)})")
    report = "📊 ملخص تثبيت المكتبات:\n"
    report += f"✅ نجح: {len(success)}\n❌ فشل: {len(failed)}\n"
    if failed:
        report += "\nالمكتبات التي فشل تثبيتها:\n" + "\n".join(failed[:5])
    bot.send_message(chat_id, report)

# ====== دوال تشغيل/ايقاف البوت ======
def kill_process_tree(process):
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
        parent.kill()
    except Exception as e:
        logger.error(f"Error killing process tree: {e}")

def stop_running_bot(chat_id):
    if chat_id in bot_scripts:
        process_info = bot_scripts[chat_id]
        try:
            kill_process_tree(process_info['process'])
            duration = datetime.now() - process_info['start_time']
            hours, remainder = divmod(duration.total_seconds(), 3600)
            minutes, seconds = divmod(remainder, 60)
            report_msg = f"⏹ تم إيقاف البوت {os.path.basename(process_info['folder_path'])}\n⏱ مدة التشغيل: {int(hours)}h {int(minutes)}m {int(seconds)}s"
            bot.send_message(chat_id, report_msg)
            del bot_scripts[chat_id]
        except Exception as e:
            bot.send_message(chat_id, f"❌ حدث خطأ أثناء إيقاف البوت: {str(e)}")
    else:
        bot.send_message(chat_id, "⚠️ لا يوجد بوت يعمل حالياً.")

# ====== واجهة المستخدم والأوامر ======
def create_main_menu(user_id):
    markup = types.InlineKeyboardMarkup()
    buttons = [
        types.InlineKeyboardButton('📤 رفع ملف', callback_data='upload'),
        types.InlineKeyboardButton('⚡ سرعة البوت', callback_data='speed'),
        types.InlineKeyboardButton('📦 تثبيت مكتبة', callback_data='install_lib'),
        types.InlineKeyboardButton('📞 تواصل', url=f'https://t.me/{YOUR_USERNAME[1:]}')
    ]
    if user_id == ADMIN_ID:
        admin_buttons = [
            types.InlineKeyboardButton('💳 الاشتراكات', callback_data='subscription'),
            types.InlineKeyboardButton('📊 إحصائيات', callback_data='stats'),
            types.InlineKeyboardButton('🔒 قفل البوت', callback_data='lock_bot'),
            types.InlineKeyboardButton('🔓 فتح البوت', callback_data='unlock_bot'),
            types.InlineKeyboardButton('🔓 فتح بدون اشتراك', callback_data='free_mode'),
            types.InlineKeyboardButton('📢 إذاعة', callback_data='broadcast'),
            types.InlineKeyboardButton(f'⚙️ التثبيت التلقائي: {"✅" if AUTO_INSTALL else "❌"}', callback_data='toggle_auto_install')
        ]
        buttons.extend(admin_buttons)
    markup.add(*buttons[:3])
    if user_id == ADMIN_ID:
        markup.add(*buttons[3:6])
        markup.add(*buttons[6:9])
    markup.add(buttons[3])
    return markup

@bot.message_handler(commands=['start'])
def send_welcome(message):
    user_id = message.from_user.id
    bot.send_message(message.chat.id, "مرحباً! البوت شغال ✅", reply_markup=create_main_menu(user_id))

# ====== تشغيل البوت مع Flask ======
if __name__ == "__main__":
    keep_alive()
    bot.infinity_polling()