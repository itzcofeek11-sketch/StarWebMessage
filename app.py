import os
import time
import sqlite3
import json
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify, render_template_string, session, redirect, url_for, send_from_directory
from flask_session import Session
from werkzeug.utils import secure_filename
from pywebpush import webpush, WebPushException

app = Flask(__name__)
app.config['SECRET_KEY'] = 'super-secret-key-change-in-production'
app.config['SESSION_TYPE'] = 'filesystem'
app.config['UPLOAD_FOLDER'] = 'static/avatars'
app.config['MAX_CONTENT_LENGTH'] = 2 * 1024 * 1024
Session(app)

os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs('static', exist_ok=True)

# ============== VAPID КЛЮЧИ ДЛЯ PUSH-УВЕДОМЛЕНИЙ ==============
# Сгенерируйте свои ключи (скрипт в описании) и вставьте сюда
VAPID_PUBLIC_KEY = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEsfsGoavg8QE9X7sB2onb7fh4m7kVwpkkF0mQMIDHJjFAByg0mOmitw4k2ZTGsza7chHkhJt-HswJwn1EduOj5A"          # Замените на реальный
VAPID_PRIVATE_KEY = "MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgOraHZWvhFmF84Xoy8w2r8nypRt1v9gfk-RjBeEsoDfChRANCAASx-wahq-DxAT1fuwHaidvt-HibuRXCmSQXSZAwgMcmMUAHKDSY6aK3DiTZlMazNrtyEeSEm34ezAnCfUR246Pk"        # Замените на реальный
VAPID_CLAIMS = {"sub": "mailto:itzcofeek11@gmail.com"} # Замените на свой email
# Если push не нужны, оставьте как есть – уведомления не будут отправляться
# ===============================================================

# Часовой пояс Екатеринбурга (UTC+5)
EKAT_TZ = timezone(timedelta(hours=5))

# Создаём заглушку аватара по умолчанию
default_avatar_path = 'static/default_avatar.png'
if not os.path.exists(default_avatar_path):
    with open(default_avatar_path, 'wb') as f:
        f.write(b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100"><circle cx="50" cy="50" r="50" fill="#b0bec5"/><text x="50" y="67" font-size="45" text-anchor="middle" fill="white" dy=".3em">?</text></svg>')

DATABASE = 'messenger.db'

def init_db():
    conn = sqlite3.connect(DATABASE)
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS users
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  phone TEXT UNIQUE NOT NULL,
                  username TEXT UNIQUE NOT NULL,
                  avatar TEXT DEFAULT '',
                  bio TEXT DEFAULT '',
                  birthdate TEXT DEFAULT '',
                  registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS chats
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  type TEXT DEFAULT 'private',
                  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS chat_members
                 (chat_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY (chat_id, user_id),
                  FOREIGN KEY(chat_id) REFERENCES chats(id),
                  FOREIGN KEY(user_id) REFERENCES users(id))''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS messages
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  chat_id INTEGER NOT NULL,
                  user_id INTEGER NOT NULL,
                  username TEXT NOT NULL,
                  avatar TEXT DEFAULT '',
                  text TEXT NOT NULL,
                  timestamp TEXT NOT NULL,
                  is_edited BOOLEAN DEFAULT 0,
                  edited_at TIMESTAMP,
                  deleted BOOLEAN DEFAULT 0,
                  FOREIGN KEY(chat_id) REFERENCES chats(id),
                  FOREIGN KEY(user_id) REFERENCES users(id))''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS push_subscriptions
                 (user_id INTEGER PRIMARY KEY,
                  endpoint TEXT NOT NULL,
                  p256dh TEXT NOT NULL,
                  auth TEXT NOT NULL,
                  FOREIGN KEY(user_id) REFERENCES users(id))''')
    
    # Миграции для существующих таблиц
    c.execute("PRAGMA table_info(messages)")
    msg_columns = [col[1] for col in c.fetchall()]
    if 'avatar' not in msg_columns:
        c.execute("ALTER TABLE messages ADD COLUMN avatar TEXT DEFAULT ''")
    if 'is_edited' not in msg_columns:
        c.execute("ALTER TABLE messages ADD COLUMN is_edited BOOLEAN DEFAULT 0")
    if 'edited_at' not in msg_columns:
        c.execute("ALTER TABLE messages ADD COLUMN edited_at TIMESTAMP")
    if 'deleted' not in msg_columns:
        c.execute("ALTER TABLE messages ADD COLUMN deleted BOOLEAN DEFAULT 0")
    
    c.execute("PRAGMA table_info(users)")
    user_columns = [col[1] for col in c.fetchall()]
    if 'last_seen' not in user_columns:
        c.execute("ALTER TABLE users ADD COLUMN last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
    
    conn.commit()
    conn.close()

init_db()

# Хранилище статусов печатания (в памяти)
typing_status = {}

def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def update_last_seen(user_id):
    conn = get_db()
    conn.execute('UPDATE users SET last_seen = CURRENT_TIMESTAMP WHERE id = ?', (user_id,))
    conn.commit()
    conn.close()

def is_user_online(user_id):
    conn = get_db()
    user = conn.execute('SELECT last_seen FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    if user:
        last = datetime.strptime(user['last_seen'], '%Y-%m-%d %H:%M:%S')
        return (datetime.now() - last) < timedelta(minutes=2)
    return False

def get_user_by_phone(phone):
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE phone = ?', (phone,)).fetchone()
    conn.close()
    return user

def get_user_by_username(username):
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
    conn.close()
    return user

def get_user_by_id(user_id):
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    return user

def create_user(phone, username):
    conn = get_db()
    try:
        conn.execute('INSERT INTO users (phone, username) VALUES (?, ?)', (phone, username))
        conn.commit()
        return conn.execute('SELECT last_insert_rowid()').fetchone()[0]
    except sqlite3.IntegrityError:
        return None
    finally:
        conn.close()

def update_user(user_id, phone=None, username=None, avatar=None, bio=None, birthdate=None):
    conn = get_db()
    try:
        updates = []
        params = []
        if phone:
            updates.append('phone = ?')
            params.append(phone)
        if username:
            updates.append('username = ?')
            params.append(username)
        if avatar is not None:
            updates.append('avatar = ?')
            params.append(avatar)
        if bio is not None:
            updates.append('bio = ?')
            params.append(bio)
        if birthdate is not None:
            updates.append('birthdate = ?')
            params.append(birthdate)
        if updates:
            params.append(user_id)
            conn.execute(f'UPDATE users SET {", ".join(updates)} WHERE id = ?', params)
            conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()

def search_users_except(user_id, query):
    conn = get_db()
    users = conn.execute(
        'SELECT id, username, avatar FROM users WHERE id != ? AND LOWER(username) LIKE ? ORDER BY username',
        (user_id, f'%{query.lower()}%')
    ).fetchall()
    conn.close()
    return users

def get_or_create_private_chat(user1_id, user2_id):
    conn = get_db()
    chat_id = conn.execute('''
        SELECT cm1.chat_id
        FROM chat_members cm1
        JOIN chat_members cm2 ON cm1.chat_id = cm2.chat_id
        WHERE cm1.user_id = ? AND cm2.user_id = ?
          AND cm1.chat_id IN (SELECT chat_id FROM chat_members GROUP BY chat_id HAVING COUNT(*) = 2)
    ''', (user1_id, user2_id)).fetchone()
    
    if chat_id:
        conn.close()
        return chat_id[0]
    
    conn.execute('INSERT INTO chats (type) VALUES (?)', ('private',))
    new_chat_id = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
    conn.execute('INSERT INTO chat_members (chat_id, user_id) VALUES (?, ?)', (new_chat_id, user1_id))
    conn.execute('INSERT INTO chat_members (chat_id, user_id) VALUES (?, ?)', (new_chat_id, user2_id))
    conn.commit()
    conn.close()
    return new_chat_id

def get_user_chats(user_id):
    conn = get_db()
    chats = conn.execute('''
        SELECT c.id as chat_id,
               u.id as other_user_id,
               u.username as other_username,
               u.avatar as other_avatar
        FROM chats c
        JOIN chat_members cm ON c.id = cm.chat_id
        JOIN chat_members cm2 ON c.id = cm2.chat_id AND cm2.user_id != ?
        JOIN users u ON cm2.user_id = u.id
        WHERE cm.user_id = ? AND c.type = 'private'
        ORDER BY c.id DESC
    ''', (user_id, user_id)).fetchall()
    conn.close()
    return chats

def is_chat_member(chat_id, user_id):
    conn = get_db()
    member = conn.execute('SELECT 1 FROM chat_members WHERE chat_id = ? AND user_id = ?',
                          (chat_id, user_id)).fetchone()
    conn.close()
    return member is not None

def save_message(chat_id, user_id, username, avatar, text, timestamp):
    conn = get_db()
    conn.execute('INSERT INTO messages (chat_id, user_id, username, avatar, text, timestamp, is_edited, deleted) VALUES (?, ?, ?, ?, ?, ?, 0, 0)',
                 (chat_id, user_id, username, avatar, text, timestamp))
    conn.commit()
    conn.close()

def edit_message(message_id, user_id, new_text):
    conn = get_db()
    msg = conn.execute('SELECT user_id FROM messages WHERE id = ?', (message_id,)).fetchone()
    if not msg or msg['user_id'] != user_id:
        conn.close()
        return False
    conn.execute('UPDATE messages SET text = ?, is_edited = 1, edited_at = CURRENT_TIMESTAMP WHERE id = ?',
                 (new_text, message_id))
    conn.commit()
    conn.close()
    return True

def delete_message(message_id, user_id):
    conn = get_db()
    msg = conn.execute('SELECT user_id FROM messages WHERE id = ?', (message_id,)).fetchone()
    if not msg or msg['user_id'] != user_id:
        conn.close()
        return False
    conn.execute('UPDATE messages SET deleted = 1 WHERE id = ?', (message_id,))
    conn.commit()
    conn.close()
    return True

def get_recent_messages(chat_id, limit=100):
    conn = get_db()
    messages = conn.execute(
        'SELECT id, username, avatar, text, timestamp, is_edited FROM messages WHERE chat_id = ? AND deleted = 0 ORDER BY id DESC LIMIT ?',
        (chat_id, limit)
    ).fetchall()
    conn.close()
    return list(reversed(messages))

def get_new_messages(chat_id, last_id):
    conn = get_db()
    messages = conn.execute(
        'SELECT id, username, avatar, text, timestamp, is_edited FROM messages WHERE chat_id = ? AND id > ? AND deleted = 0 ORDER BY id ASC',
        (chat_id, last_id)
    ).fetchall()
    conn.close()
    return messages

def get_other_user_in_chat(chat_id, current_user_id):
    conn = get_db()
    other = conn.execute('''
        SELECT u.id, u.username, u.avatar
        FROM chat_members cm
        JOIN users u ON cm.user_id = u.id
        WHERE cm.chat_id = ? AND cm.user_id != ?
    ''', (chat_id, current_user_id)).fetchone()
    conn.close()
    return other

def set_typing(chat_id, user_id):
    if chat_id not in typing_status:
        typing_status[chat_id] = {}
    typing_status[chat_id][user_id] = time.time()

def get_typing_users(chat_id, exclude_user_id):
    now = time.time()
    users = []
    if chat_id in typing_status:
        for uid, ts in typing_status[chat_id].items():
            if uid != exclude_user_id and now - ts < 2:
                users.append(uid)
    return users

def send_push_notification(user_id, title, body, url='/'):
    # Если ключи не настроены – не отправляем
    if not VAPID_PRIVATE_KEY or VAPID_PRIVATE_KEY == "ВАШ_ПРИВАТНЫЙ_КЛЮЧ":
        return False
    conn = get_db()
    sub = conn.execute('SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ?', (user_id,)).fetchone()
    conn.close()
    if not sub:
        return False
    subscription_info = {
        "endpoint": sub['endpoint'],
        "keys": {
            "p256dh": sub['p256dh'],
            "auth": sub['auth']
        }
    }
    try:
        webpush(
            subscription_info=subscription_info,
            data=json.dumps({"title": title, "body": body, "url": url}),
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims=VAPID_CLAIMS
        )
        return True
    except WebPushException as e:
        print(f"Push error: {e}")
        if e.response and e.response.status_code == 410:
            # Подписка устарела – удаляем
            conn = get_db()
            conn.execute('DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?', (user_id, sub['endpoint']))
            conn.commit()
            conn.close()
        return False

# ---------- Маршруты ----------
@app.route('/static/<path:filename>')
def static_files(filename):
    return send_from_directory('static', filename)

@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    update_last_seen(session['user_id'])
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    conn.close()
    chats = get_user_chats(session['user_id'])
    return render_template_string(CHATS_LIST_TEMPLATE, current_username=user['username'], current_avatar=user['avatar'], chats=chats, vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    update_last_seen(session['user_id'])
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    conn.close()
    return render_template_string(PROFILE_TEMPLATE, username=user['username'], phone=user['phone'], avatar=user['avatar'], bio=user['bio'], birthdate=user['birthdate'], registered_at=user['registered_at'], vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        phone = request.form.get('phone', '').strip()
        if not phone:
            error = 'Введите номер'
        else:
            user = get_user_by_phone(phone)
            if user:
                session['user_id'] = user['id']
                session['username'] = user['username']
                session['phone'] = user['phone']
                update_last_seen(user['id'])
                return redirect(url_for('index'))
            else:
                error = 'Пользователь не найден'
    return render_template_string(LOGIN_REGISTER_TEMPLATE, error=error, vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/register', methods=['GET', 'POST'])
def register():
    error = message = None
    active_tab = 'login'
    if request.method == 'POST':
        phone = request.form.get('phone', '').strip()
        username = request.form.get('username', '').strip()
        active_tab = 'register'
        if not phone or not username:
            error = 'Все поля обязательны'
        elif get_user_by_phone(phone):
            error = 'Номер уже зарегистрирован'
        elif get_user_by_username(username):
            error = 'Имя занято'
        else:
            if create_user(phone, username):
                message = 'Успешно! Теперь войдите.'
                active_tab = 'login'
            else:
                error = 'Ошибка регистрации'
    return render_template_string(LOGIN_REGISTER_TEMPLATE, error=error, message=message, active_tab=active_tab, vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    update_last_seen(session['user_id'])
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    conn.close()
    error = success = None
    avatar_path = user['avatar'] if user else ''
    if request.method == 'POST':
        new_phone = request.form.get('phone', '').strip()
        new_username = request.form.get('username', '').strip()
        new_bio = request.form.get('bio', '').strip()
        new_birthdate = request.form.get('birthdate', '').strip()
        if 'avatar' in request.files:
            file = request.files['avatar']
            if file and file.filename:
                ext = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else 'png'
                filename = secure_filename(f"{session['user_id']}_{int(time.time())}.{ext}")
                filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                file.save(filepath)
                avatar_path = f"/static/avatars/{filename}"
        if not new_phone or not new_username:
            error = 'Телефон и username обязательны'
        else:
            conn = get_db()
            existing_phone = conn.execute('SELECT id FROM users WHERE phone = ? AND id != ?', (new_phone, session['user_id'])).fetchone()
            existing_username = conn.execute('SELECT id FROM users WHERE username = ? AND id != ?', (new_username, session['user_id'])).fetchone()
            conn.close()
            if existing_phone:
                error = 'Номер уже используется'
            elif existing_username:
                error = 'Имя занято'
            else:
                if update_user(session['user_id'], new_phone, new_username, avatar_path, new_bio, new_birthdate):
                    session['phone'] = new_phone
                    session['username'] = new_username
                    success = 'Сохранено!'
                else:
                    error = 'Ошибка'
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    conn.close()
    return render_template_string(SETTINGS_TEMPLATE, phone=user['phone'], username=user['username'], avatar=user['avatar'] or '', bio=user['bio'] or '', birthdate=user['birthdate'] or '', error=error, success=success, vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/search_users')
def search_users():
    if 'user_id' not in session:
        return jsonify({'users': []})
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({'users': []})
    users = search_users_except(session['user_id'], q)
    return jsonify({'users': [{'id': u['id'], 'username': u['username'], 'avatar': u['avatar']} for u in users]})

@app.route('/start_chat/<int:other_id>')
def start_chat(other_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    if other_id == session['user_id']:
        return redirect(url_for('index'))
    chat_id = get_or_create_private_chat(session['user_id'], other_id)
    return redirect(url_for('chat', chat_id=chat_id))

@app.route('/chat/<int:chat_id>')
def chat(chat_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    update_last_seen(session['user_id'])
    if not is_chat_member(chat_id, session['user_id']):
        return redirect(url_for('index'))
    other = get_other_user_in_chat(chat_id, session['user_id'])
    if not other:
        return redirect(url_for('index'))
    return render_template_string(CHAT_TEMPLATE, chat_id=chat_id, chat_name=other['username'], current_username=session['username'], vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/get_all_messages')
def get_all_messages():
    if 'user_id' not in session:
        return jsonify({'messages': []})
    chat_id = request.args.get('chat_id', type=int)
    if not chat_id or not is_chat_member(chat_id, session['user_id']):
        return jsonify({'messages': []})
    msgs = get_recent_messages(chat_id, 100)
    return jsonify({'messages': [{'id': m['id'], 'username': m['username'], 'avatar': m['avatar'], 'text': m['text'], 'timestamp': m['timestamp'], 'is_edited': m['is_edited']} for m in msgs]})

@app.route('/get_messages')
def get_messages():
    if 'user_id' not in session:
        return jsonify({'messages': []})
    chat_id = request.args.get('chat_id', type=int)
    last_id = request.args.get('last_id', 0, type=int)
    if not chat_id or not is_chat_member(chat_id, session['user_id']):
        return jsonify({'messages': []})
    msgs = get_new_messages(chat_id, last_id)
    return jsonify({'messages': [{'id': m['id'], 'username': m['username'], 'avatar': m['avatar'], 'text': m['text'], 'timestamp': m['timestamp'], 'is_edited': m['is_edited']} for m in msgs]})

@app.route('/send_message', methods=['POST'])
def send_message():
    if 'user_id' not in session:
        return jsonify({'success': False, 'error': 'Not authorized'}), 401
    data = request.get_json()
    if not data:
        return jsonify({'success': False}), 400
    chat_id = data.get('chat_id')
    text = data.get('text', '').strip()
    if not chat_id or not text:
        return jsonify({'success': False}), 400
    try:
        chat_id = int(chat_id)
    except:
        return jsonify({'success': False}), 400
    if not is_chat_member(chat_id, session['user_id']):
        return jsonify({'success': False}), 403
    text = text[:500]
    timestamp = datetime.now(EKAT_TZ).strftime('%H:%M')
    conn = get_db()
    user = conn.execute('SELECT avatar FROM users WHERE id = ?', (session['user_id'],)).fetchone()
    avatar = user['avatar'] if user else ''
    conn.close()
    save_message(chat_id, session['user_id'], session['username'], avatar, text, timestamp)
    
    other = get_other_user_in_chat(chat_id, session['user_id'])
    if other:
        send_push_notification(
            other['id'],
            title=session['username'],
            body=text,
            url=f'/chat/{chat_id}'
        )
    
    return jsonify({'success': True})

@app.route('/update_last_seen', methods=['POST'])
def route_update_last_seen():
    if 'user_id' in session:
        update_last_seen(session['user_id'])
    return '', 204

@app.route('/typing', methods=['POST'])
def typing():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json()
    chat_id = data.get('chat_id')
    if not chat_id:
        return jsonify({'error': 'Bad request'}), 400
    set_typing(chat_id, session['user_id'])
    return jsonify({'success': True})

@app.route('/get_typing/<int:chat_id>')
def get_typing(chat_id):
    if 'user_id' not in session:
        return jsonify([])
    typing_user_ids = get_typing_users(chat_id, session['user_id'])
    conn = get_db()
    users = []
    for uid in typing_user_ids:
        user = conn.execute('SELECT username FROM users WHERE id = ?', (uid,)).fetchone()
        if user:
            users.append(user['username'])
    conn.close()
    return jsonify(users)

@app.route('/user_status/<int:user_id>')
def user_status(user_id):
    if 'user_id' not in session:
        return jsonify({'online': False})
    online = is_user_online(user_id)
    return jsonify({'online': online})

@app.route('/edit_message', methods=['POST'])
def edit_message_route():
    if 'user_id' not in session:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 401
    data = request.get_json()
    message_id = data.get('message_id')
    new_text = data.get('text', '').strip()
    if not message_id or not new_text:
        return jsonify({'success': False, 'error': 'Missing data'}), 400
    if edit_message(message_id, session['user_id'], new_text[:500]):
        return jsonify({'success': True})
    else:
        return jsonify({'success': False, 'error': 'Cannot edit'}), 403

@app.route('/delete_message', methods=['POST'])
def delete_message_route():
    if 'user_id' not in session:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 401
    data = request.get_json()
    message_id = data.get('message_id')
    if not message_id:
        return jsonify({'success': False, 'error': 'Missing data'}), 400
    if delete_message(message_id, session['user_id']):
        return jsonify({'success': True})
    else:
        return jsonify({'success': False, 'error': 'Cannot delete'}), 403

@app.route('/all_users')
def all_users():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    conn = get_db()
    users = conn.execute('SELECT id, username, phone, registered_at, last_seen FROM users ORDER BY registered_at DESC').fetchall()
    conn.close()
    return render_template_string(ALL_USERS_TEMPLATE, users=users, vapid_public_key=VAPID_PUBLIC_KEY)

@app.route('/api/subscribe', methods=['POST'])
def subscribe():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json()
    endpoint = data.get('endpoint')
    p256dh = data.get('keys', {}).get('p256dh')
    auth = data.get('keys', {}).get('auth')
    if not all([endpoint, p256dh, auth]):
        return jsonify({'error': 'Invalid subscription'}), 400
    
    conn = get_db()
    conn.execute('REPLACE INTO push_subscriptions (user_id, endpoint, p256dh, auth) VALUES (?, ?, ?, ?)',
                 (session['user_id'], endpoint, p256dh, auth))
    conn.commit()
    conn.close()
    return jsonify({'success': True})

@app.route('/api/unsubscribe', methods=['POST'])
def unsubscribe():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json()
    endpoint = data.get('endpoint')
    conn = get_db()
    conn.execute('DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?', (session['user_id'], endpoint))
    conn.commit()
    conn.close()
    return jsonify({'success': True})

# ---------- HTML ШАБЛОНЫ ----------
BASE_STYLE = r'''
    :root {
        --tg-bg: #e7ebf0;
        --tg-header: #2b5278;
        --tg-header-text: white;
        --tg-chat-bg: #f5f7fa;
        --tg-bubble-other: white;
        --tg-bubble-own: #e3f2e9;
        --tg-text-primary: #1f2c3a;
        --tg-text-secondary: #6c7883;
        --tg-border: #d0d7de;
        --tg-nav-bg: white;
        --tg-nav-active: #2b5278;
        --tg-nav-inactive: #8e9ba8;
        --tg-shadow: 0 1px 3px rgba(0,0,0,0.08);
        --toast-bg: #2b5278;
        --toast-text: white;
    }
    body.dark {
        --tg-bg: #1a1a1a;
        --tg-header: #1e3a5f;
        --tg-header-text: #f0f0f0;
        --tg-chat-bg: #1e1e1e;
        --tg-bubble-other: #2d2d2d;
        --tg-bubble-own: #2b5278;
        --tg-text-primary: #e0e0e0;
        --tg-text-secondary: #aaa;
        --tg-border: #444;
        --tg-nav-bg: #2d2d2d;
        --tg-nav-active: #4f9cf7;
        --tg-nav-inactive: #aaa;
        --tg-shadow: 0 1px 3px rgba(0,0,0,0.3);
        --toast-bg: #1e3a5f;
        --toast-text: #f0f0f0;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
        background: var(--tg-bg);
        color: var(--tg-text-primary);
        margin: 0;
        display: flex;
        justify-content: center;
        align-items: center;
        min-height: 100vh;
        transition: background 0.2s;
    }
    .app-wrapper {
        width: 100%;
        max-width: 600px;
        height: 100vh;
        display: flex;
        flex-direction: column;
        background: var(--tg-nav-bg);
        box-shadow: var(--tg-shadow);
        border-left: 1px solid var(--tg-border);
        border-right: 1px solid var(--tg-border);
        overflow: hidden;
        position: relative;
    }
    @media (min-width: 640px) {
        body { padding: 16px; }
        .app-wrapper {
            height: 90vh;
            min-height: 600px;
            border-radius: 12px;
            border: 1px solid var(--tg-border);
        }
    }
    .app-header {
        background: var(--tg-header);
        color: var(--tg-header-text);
        padding: 10px 16px;
        display: flex;
        align-items: center;
        justify-content: space-between;
        border-bottom: 1px solid var(--tg-border);
        flex-shrink: 0;
    }
    .content {
        flex: 1;
        overflow-y: auto;
        background: var(--tg-chat-bg);
    }
    .bottom-nav {
        background: var(--tg-nav-bg);
        border-top: 1px solid var(--tg-border);
        display: flex;
        justify-content: space-around;
        padding: 6px 0;
        flex-shrink: 0;
    }
    .nav-item {
        display: flex;
        flex-direction: column;
        align-items: center;
        text-decoration: none;
        color: var(--tg-nav-inactive);
        font-size: 0.7rem;
        transition: color 0.2s;
        flex: 1;
    }
    .nav-item.active { color: var(--tg-nav-active); }
    .nav-icon { font-size: 1.4rem; margin-bottom: 2px; }
    
    .chat-item, .user-item {
        display: flex;
        align-items: center;
        padding: 10px 16px;
        cursor: pointer;
        text-decoration: none;
        color: inherit;
        border-bottom: 1px solid var(--tg-border);
        background: var(--tg-nav-bg);
        position: relative;
    }
    .chat-item:hover, .user-item:hover { background: rgba(0,0,0,0.03); }
    .chat-avatar {
        width: 50px; height: 50px;
        border-radius: 50%;
        background: var(--tg-header);
        color: white;
        display: flex;
        align-items: center;
        justify-content: center;
        font-weight: 500;
        font-size: 20px;
        margin-right: 12px;
        object-fit: cover;
    }
    .chat-info { flex: 1; }
    .chat-name { font-weight: 600; font-size: 1rem; }
    .chat-preview { color: var(--tg-text-secondary); font-size: 0.85rem; margin-top: 2px; }
    
    .section-title {
        font-size: 0.8rem;
        font-weight: 600;
        color: var(--tg-text-secondary);
        margin: 12px 16px 4px;
        text-transform: uppercase;
        letter-spacing: 0.3px;
    }
    .empty-state { text-align: center; color: var(--tg-text-secondary); padding: 30px; }
    
    .search-box {
        padding: 8px 12px;
        background: var(--tg-nav-bg);
        border-bottom: 1px solid var(--tg-border);
        display: flex;
        gap: 8px;
    }
    .search-input {
        flex: 1;
        padding: 8px 12px 8px 36px;
        border: none;
        border-radius: 10px;
        font-size: 0.95rem;
        outline: none;
        background: var(--tg-chat-bg) url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="%236c7883" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>') no-repeat 12px center;
        background-size: 16px;
        color: var(--tg-text-primary);
    }
    .refresh-btn {
        border: none;
        background: var(--tg-header);
        color: white;
        width: 40px; height: 40px;
        border-radius: 50%;
        display: flex;
        align-items: center;
        justify-content: center;
        cursor: pointer;
        font-size: 18px;
    }
    
    .chat-header {
        background: var(--tg-header);
        color: var(--tg-header-text);
        padding: 8px 12px;
        display: flex;
        align-items: center;
        gap: 8px;
        border-bottom: 1px solid var(--tg-border);
    }
    .back-btn {
        background: none;
        border: none;
        color: var(--tg-header-text);
        font-size: 1.8rem;
        cursor: pointer;
        text-decoration: none;
        line-height: 1;
    }
    .chat-header h3 {
        font-weight: 500;
        font-size: 1.1rem;
        flex: 1;
    }
    .status-badge {
        font-size: 0.75rem;
        background: rgba(255,255,255,0.15);
        padding: 4px 10px;
        border-radius: 20px;
        display: flex;
        align-items: center;
        gap: 4px;
    }
    .status-dot { width: 6px; height: 6px; border-radius: 50%; background: #4caf50; }
    
    .messages-area {
        flex: 1;
        overflow-y: auto;
        padding: 12px 12px;
        background: var(--tg-chat-bg);
        display: flex;
        flex-direction: column;
        gap: 6px;
    }
    .message-wrapper {
        display: flex;
        width: 100%;
        gap: 8px;
        position: relative;
    }
    .message-wrapper.own { justify-content: flex-end; }
    .message-avatar {
        width: 36px; height: 36px;
        border-radius: 50%;
        object-fit: cover;
        flex-shrink: 0;
    }
    .message-wrapper.own .message-avatar { display: none; }
    .message-content { max-width: 75%; }
    .message-bubble {
        padding: 8px 12px;
        border-radius: 18px;
        position: relative;
        word-break: break-word;
        box-shadow: 0 1px 2px rgba(0,0,0,0.05);
        line-height: 1.4;
    }
    .message-wrapper:not(.own) .message-bubble {
        background: var(--tg-bubble-other);
        border-top-left-radius: 4px;
    }
    .message-wrapper.own .message-bubble {
        background: var(--tg-bubble-own);
        border-top-right-radius: 4px;
    }
    .sender-name {
        font-size: 0.75rem;
        font-weight: 600;
        color: var(--tg-nav-active);
        margin-bottom: 2px;
    }
    .message-wrapper.own .sender-name { display: none; }
    .message-text { font-size: 0.95rem; white-space: pre-wrap; }
    .message-actions {
        display: flex;
        gap: 8px;
        justify-content: flex-end;
        margin-top: 4px;
        font-size: 0.75rem;
        opacity: 0.6;
        transition: opacity 0.2s;
    }
    .message-wrapper:hover .message-actions { opacity: 1; }
    .message-actions span {
        cursor: pointer;
        padding: 2px;
    }
    .message-meta {
        display: flex;
        justify-content: flex-end;
        align-items: center;
        gap: 3px;
        margin-top: 4px;
        font-size: 0.65rem;
        color: var(--tg-text-secondary);
    }
    .double-check { color: #4fae4e; font-size: 0.9rem; }
    .edited-mark { font-style: italic; margin-left: 4px; }
    
    .input-panel {
        background: var(--tg-nav-bg);
        padding: 8px 12px;
        border-top: 1px solid var(--tg-border);
        display: flex;
        align-items: center;
        gap: 8px;
    }
    #msg-input {
        flex: 1;
        padding: 10px 14px;
        border: none;
        border-radius: 24px;
        font-size: 0.95rem;
        outline: none;
        background: var(--tg-chat-bg);
        color: var(--tg-text-primary);
    }
    .send-button {
        background: var(--tg-header);
        border: none;
        color: white;
        width: 42px; height: 42px;
        border-radius: 50%;
        display: flex;
        align-items: center;
        justify-content: center;
        cursor: pointer;
        font-size: 18px;
    }
    .send-button:disabled { opacity: 0.6; }
    
    .sound-btn {
        background: none;
        border: none;
        color: var(--tg-header-text);
        font-size: 1.3rem;
        cursor: pointer;
        padding: 4px 8px;
        border-radius: 20px;
        transition: background 0.2s;
    }
    .sound-btn.active {
        color: #4caf50;
    }
    .sound-btn:hover {
        background: rgba(255,255,255,0.1);
    }
    
    .toast-container {
        position: fixed;
        top: 20px;
        left: 50%;
        transform: translateX(-50%);
        z-index: 9999;
        pointer-events: none;
    }
    .toast {
        background: var(--toast-bg);
        color: var(--toast-text);
        padding: 12px 20px;
        border-radius: 30px;
        box-shadow: 0 4px 12px rgba(0,0,0,0.15);
        margin-bottom: 10px;
        display: flex;
        align-items: center;
        gap: 12px;
        animation: slideDown 0.3s ease-out;
        pointer-events: auto;
        max-width: 300px;
    }
    .toast-avatar {
        width: 32px;
        height: 32px;
        border-radius: 50%;
        object-fit: cover;
    }
    .toast-content {
        flex: 1;
    }
    .toast-name {
        font-weight: 600;
        font-size: 0.9rem;
    }
    .toast-text {
        font-size: 0.85rem;
        opacity: 0.9;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }
    @keyframes slideDown {
        from { opacity: 0; transform: translateY(-20px); }
        to { opacity: 1; transform: translateY(0); }
    }
    
    .profile-header {
        display: flex;
        flex-direction: column;
        align-items: center;
        padding: 30px 20px 20px;
        background: var(--tg-nav-bg);
        border-bottom: 1px solid var(--tg-border);
    }
    .profile-avatar {
        width: 100px; height: 100px;
        border-radius: 50%;
        object-fit: cover;
        border: 2px solid var(--tg-header);
        margin-bottom: 12px;
    }
    .profile-username { font-size: 1.5rem; font-weight: 600; }
    .profile-phone { color: var(--tg-text-secondary); margin-top: 4px; }
    .profile-bio { margin-top: 12px; text-align: center; }
    .profile-field {
        padding: 14px 20px;
        border-bottom: 1px solid var(--tg-border);
        display: flex;
        background: var(--tg-nav-bg);
    }
    .field-label { width: 100px; color: var(--tg-text-secondary); }
    .edit-btn {
        background: var(--tg-header);
        color: white;
        border: none;
        padding: 14px;
        border-radius: 12px;
        font-size: 1rem;
        margin: 20px;
        width: calc(100% - 40px);
        text-align: center;
        text-decoration: none;
        display: block;
    }
    
    .settings-content { padding: 20px; background: var(--tg-nav-bg); }
    .form-group { margin-bottom: 20px; }
    label { display: block; margin-bottom: 6px; color: var(--tg-text-secondary); font-size: 0.85rem; }
    input, textarea {
        width: 100%;
        padding: 12px 14px;
        border: 1px solid var(--tg-border);
        border-radius: 12px;
        font-size: 0.95rem;
        outline: none;
        background: var(--tg-chat-bg);
        color: var(--tg-text-primary);
    }
    .buttons { display: flex; gap: 12px; margin-top: 20px; }
    .save-btn {
        background: var(--tg-header);
        color: white;
        border: none;
        padding: 12px;
        border-radius: 12px;
        font-size: 1rem;
        cursor: pointer;
        flex: 1;
    }
    .cancel-btn {
        background: var(--tg-chat-bg);
        color: var(--tg-text-primary);
        text-decoration: none;
        text-align: center;
        padding: 12px;
        border-radius: 12px;
        border: 1px solid var(--tg-border);
        flex: 1;
    }
    .avatar-section { display: flex; align-items: center; gap: 20px; margin-bottom: 20px; }
    .avatar-preview { width: 80px; height: 80px; border-radius: 50%; object-fit: cover; border: 2px solid var(--tg-header); }
    .theme-toggle { background: none; border: none; color: var(--tg-header-text); font-size: 1.4rem; cursor: pointer; }
    
    .auth-container {
        max-width: 400px;
        width: 100%;
        padding: 30px 20px;
        background: var(--tg-nav-bg);
        border-radius: 12px;
        box-shadow: var(--tg-shadow);
        border: 1px solid var(--tg-border);
        margin: 16px;
    }
    h2 { color: var(--tg-header); margin-bottom: 20px; text-align: center; }
    .tabs { display: flex; margin-bottom: 24px; border-bottom: 1px solid var(--tg-border); }
    .tab { flex: 1; text-align: center; padding: 10px; cursor: pointer; color: var(--tg-text-secondary); }
    .tab.active { color: var(--tg-header); border-bottom: 2px solid var(--tg-header); }
    button { width: 100%; padding: 12px; background: var(--tg-header); color: white; border: none; border-radius: 12px; font-size: 1rem; cursor: pointer; }
    .error { color: #d32f2f; margin-top: 10px; text-align: center; }
    .info { color: #2e7d32; text-align: center; }
    .typing-indicator {
        font-size: 0.75rem;
        color: var(--tg-text-secondary);
        padding: 4px 12px;
        font-style: italic;
    }
'''

LOGIN_REGISTER_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=yes">
    <title>Вход / Регистрация</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<button class="theme-toggle" id="theme-toggle" style="position: absolute; top: 16px; right: 16px;">🌙</button>
<div class="auth-container">
    <h2>Telegram Messenger</h2>
    <div class="tabs">
        <div class="tab active" id="login-tab">Вход</div>
        <div class="tab" id="register-tab">Регистрация</div>
    </div>
    <div id="login-form">
        <form method="POST" action="/login">
            <div class="form-group"><label>Номер телефона</label><input type="tel" name="phone" placeholder="+79001234567" required></div>
            <button type="submit">Войти</button>
        </form>
    </div>
    <div id="register-form" style="display: none;">
        <form method="POST" action="/register">
            <div class="form-group"><label>Номер телефона</label><input type="tel" name="phone" placeholder="+79001234567" required></div>
            <div class="form-group"><label>Имя пользователя</label><input type="text" name="username" placeholder="username" required></div>
            <button type="submit">Зарегистрироваться</button>
        </form>
    </div>
    {% if error %}<div class="error">{{ error }}</div>{% endif %}
    {% if message %}<div class="info">{{ message }}</div>{% endif %}
</div>
<script>
    const themeToggle = document.getElementById('theme-toggle');
    const currentTheme = localStorage.getItem('theme') || 'light';
    if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
    themeToggle.addEventListener('click', () => {
        document.body.classList.toggle('dark');
        const isDark = document.body.classList.contains('dark');
        localStorage.setItem('theme', isDark ? 'dark' : 'light');
        themeToggle.textContent = isDark ? '☀️' : '🌙';
    });
    document.getElementById('login-tab').addEventListener('click', function() {
        document.getElementById('login-form').style.display = 'block';
        document.getElementById('register-form').style.display = 'none';
        this.classList.add('active');
        document.getElementById('register-tab').classList.remove('active');
    });
    document.getElementById('register-tab').addEventListener('click', function() {
        document.getElementById('login-form').style.display = 'none';
        document.getElementById('register-form').style.display = 'block';
        this.classList.add('active');
        document.getElementById('login-tab').classList.remove('active');
    });
    {% if active_tab == 'register' %}document.getElementById('register-tab').click();{% endif %}
</script>
</body>
</html>
'''

CHATS_LIST_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=yes">
    <title>Чаты</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<div class="app-wrapper">
    <div class="app-header">
        <div style="display: flex; align-items: center; gap: 10px;">
            {% if current_avatar %}<img src="{{ current_avatar }}" style="width: 36px; height: 36px; border-radius: 50%; object-fit: cover;">
            {% else %}<div style="width: 36px; height: 36px; border-radius: 50%; background: #1e3a5f; display: flex; align-items: center; justify-content: center; color: white;">{{ current_username[0]|upper }}</div>{% endif %}
            <span style="font-weight: 500;">@{{ current_username }}</span>
        </div>
        <button class="theme-toggle" id="theme-toggle">🌙</button>
    </div>
    <div class="content">
        <div class="section-title">Диалоги</div>
        {% if chats %}
            {% for chat in chats %}
            <a href="/chat/{{ chat.chat_id }}" class="chat-item">
                {% if chat.other_avatar %}<img src="{{ chat.other_avatar }}" class="chat-avatar">
                {% else %}<div class="chat-avatar">{{ chat.other_username[0]|upper }}</div>{% endif %}
                <div class="chat-info">
                    <div class="chat-name">{{ chat.other_username }}</div>
                    <div class="chat-preview">личные сообщения</div>
                </div>
            </a>
            {% endfor %}
        {% else %}<div class="empty-state">Нет диалогов</div>{% endif %}
        
        <div class="section-title">Поиск контактов</div>
        <div class="search-box">
            <input type="text" id="search-input" class="search-input" placeholder="Введите username..." autocomplete="off">
            <button class="refresh-btn" id="refresh-btn">↻</button>
        </div>
        <div id="users-list"><div class="empty-state">Начните поиск</div></div>
    </div>
    <div class="bottom-nav">
        <a href="/" class="nav-item active">
            <span class="nav-icon">💬</span><span>Чаты</span>
        </a>
        <a href="/all_users" class="nav-item">
            <span class="nav-icon">👥</span><span>Все</span>
        </a>
        <a href="/settings" class="nav-item">
            <span class="nav-icon">⚙️</span><span>Настройки</span>
        </a>
        <a href="/profile" class="nav-item">
            <span class="nav-icon">👤</span><span>Профиль</span>
        </a>
    </div>
</div>
<script>
    (function(){
        const themeToggle = document.getElementById('theme-toggle');
        const currentTheme = localStorage.getItem('theme') || 'light';
        if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
        themeToggle.addEventListener('click', () => {
            document.body.classList.toggle('dark');
            localStorage.setItem('theme', document.body.classList.contains('dark') ? 'dark' : 'light');
            themeToggle.textContent = document.body.classList.contains('dark') ? '☀️' : '🌙';
        });
        
        const usersList = document.getElementById('users-list');
        const searchInput = document.getElementById('search-input');
        const refreshBtn = document.getElementById('refresh-btn');
        
        function renderUsers(users) {
            if (!users.length) { usersList.innerHTML = '<div class="empty-state">Ничего не найдено</div>'; return; }
            let html = '';
            users.forEach(user => {
                const avatar = user.avatar ? `<img src="${user.avatar}" class="chat-avatar">` : `<div class="chat-avatar">${user.username[0].toUpperCase()}</div>`;
                html += `<a href="/start_chat/${user.id}" class="user-item">${avatar}<div class="chat-info"><div class="chat-name">${user.username}</div></div></a>`;
            });
            usersList.innerHTML = html;
        }
        
        async function loadUsers(query = '') {
            if (!query.trim()) {
                usersList.innerHTML = '<div class="empty-state">Начните поиск</div>';
                return;
            }
            try {
                const response = await fetch(`/search_users?q=${encodeURIComponent(query)}`);
                const data = await response.json();
                renderUsers(data.users);
            } catch { usersList.innerHTML = '<div class="empty-state">Ошибка</div>'; }
        }
        
        let timer;
        searchInput.addEventListener('input', () => {
            clearTimeout(timer);
            timer = setTimeout(() => loadUsers(searchInput.value), 300);
        });
        refreshBtn.addEventListener('click', () => loadUsers(searchInput.value));
        
        setInterval(() => {
            fetch('/update_last_seen', { method: 'POST' });
        }, 30000);
    })();
</script>
</body>
</html>
'''

CHAT_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=1.0">
    <title>{{ chat_name }}</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<div class="app-wrapper">
    <div class="toast-container" id="toast-container"></div>
    <div class="chat-header">
        <a href="/" class="back-btn">←</a>
        <h3 id="chat-name">{{ chat_name }}</h3>
        <button class="sound-btn" id="sound-btn" title="Звук уведомлений">🔊</button>
        <button class="theme-toggle" id="theme-toggle">🌙</button>
        <div class="status-badge" id="connection-status">
            <span class="status-dot"></span><span>онлайн</span>
        </div>
    </div>
    <div class="messages-area" id="messages-container">
        <div class="empty-state">Нет сообщений</div>
    </div>
    <div class="typing-indicator" id="typing-indicator" style="display: none;"></div>
    <div class="input-panel">
        <input type="text" id="msg-input" placeholder="Сообщение" autocomplete="off">
        <button class="send-button" id="send-btn">➤</button>
    </div>
</div>
<script>
    (function(){
        const themeToggle = document.getElementById('theme-toggle');
        const currentTheme = localStorage.getItem('theme') || 'light';
        if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
        themeToggle.addEventListener('click', () => {
            document.body.classList.toggle('dark');
            localStorage.setItem('theme', document.body.classList.contains('dark') ? 'dark' : 'light');
            themeToggle.textContent = document.body.classList.contains('dark') ? '☀️' : '🌙';
        });
        
        const msgContainer = document.getElementById('messages-container');
        const msgInput = document.getElementById('msg-input');
        const sendBtn = document.getElementById('send-btn');
        const soundBtn = document.getElementById('sound-btn');
        const toastContainer = document.getElementById('toast-container');
        const typingIndicator = document.getElementById('typing-indicator');
        const currentUsername = "{{ current_username }}";
        const chatId = {{ chat_id }};
        let lastId = 0, timer, sending = false;
        let soundEnabled = localStorage.getItem('soundEnabled') === 'true';
        let originalTitle = document.title;
        let titleInterval = null;
        let typingTimer = null;
        
        let notificationsEnabled = false;
        function requestNotificationPermission() {
            if (!("Notification" in window)) return;
            if (Notification.permission === "granted") {
                notificationsEnabled = true;
            } else if (Notification.permission !== "denied") {
                Notification.requestPermission().then(permission => {
                    notificationsEnabled = (permission === "granted");
                });
            }
        }
        requestNotificationPermission();
        
        function showSystemNotification(msg) {
            if (!notificationsEnabled) return;
            if (document.visibilityState === "visible") return;
            const avatarUrl = msg.avatar && msg.avatar !== "" ? msg.avatar : "/static/default_avatar.png";
            const notification = new Notification(`Новое сообщение от ${msg.username}`, {
                body: msg.text,
                icon: avatarUrl,
                tag: `chat-${chatId}`,
                requireInteraction: false
            });
            notification.onclick = function() {
                window.focus();
                notification.close();
            };
        }
        
        const audio = new Audio("data:audio/wav;base64,UklGRlwAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YToAAAB/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f39/f38=");
        audio.volume = 0.5;
        
        function updateSoundUI() {
            soundBtn.classList.toggle('active', soundEnabled);
        }
        
        soundBtn.addEventListener('click', () => {
            if (!soundEnabled) {
                soundEnabled = true;
                localStorage.setItem('soundEnabled', 'true');
                updateSoundUI();
                audio.play().then(() => {
                    audio.pause();
                    audio.currentTime = 0;
                }).catch(e => console.log('Sound activation:', e));
            } else {
                soundEnabled = false;
                localStorage.setItem('soundEnabled', 'false');
                updateSoundUI();
            }
        });
        
        if (soundEnabled) {
            updateSoundUI();
            document.body.addEventListener('click', function activateAudio() {
                if (soundEnabled) {
                    audio.play().then(() => {
                        audio.pause();
                        audio.currentTime = 0;
                    }).catch(()=>{});
                }
                document.body.removeEventListener('click', activateAudio);
            }, { once: true });
        }
        
        function playSound() {
            if (soundEnabled) {
                audio.currentTime = 0;
                audio.play().catch(e => console.log('Sound blocked:', e));
            }
        }
        
        function showToast(msg) {
            const toast = document.createElement('div');
            toast.className = 'toast';
            const avatarHtml = msg.avatar 
                ? `<img src="${msg.avatar}" class="toast-avatar">`
                : `<div class="toast-avatar" style="background: var(--tg-header); color: white; display: flex; align-items: center; justify-content: center; font-weight: bold;">${msg.username[0].toUpperCase()}</div>`;
            toast.innerHTML = `
                ${avatarHtml}
                <div class="toast-content">
                    <div class="toast-name">${escapeHtml(msg.username)}</div>
                    <div class="toast-text">${escapeHtml(msg.text)}</div>
                </div>
            `;
            toastContainer.appendChild(toast);
            setTimeout(() => {
                toast.style.opacity = '0';
                toast.style.transform = 'translateY(-20px)';
                toast.style.transition = 'all 0.3s';
                setTimeout(() => toast.remove(), 300);
            }, 5000);
        }
        
        function startTitleFlashing() {
            if (titleInterval) return;
            titleInterval = setInterval(() => {
                document.title = document.title === originalTitle ? '🔔 Новое сообщение' : originalTitle;
            }, 1000);
        }
        
        function stopTitleFlashing() {
            if (titleInterval) {
                clearInterval(titleInterval);
                titleInterval = null;
                document.title = originalTitle;
            }
        }
        
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible') {
                stopTitleFlashing();
            }
        });
        
        function escapeHtml(text) {
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }
        
        async function editMessage(messageId, oldText) {
            const newText = prompt('Редактировать сообщение:', oldText);
            if (!newText || newText === oldText) return;
            try {
                const res = await fetch('/edit_message', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ message_id: messageId, text: newText })
                });
                const data = await res.json();
                if (data.success) {
                    const msgDiv = document.querySelector(`.message-wrapper[data-id='${messageId}']`);
                    if (msgDiv) {
                        const textSpan = msgDiv.querySelector('.message-text');
                        if (textSpan) textSpan.textContent = newText;
                        const meta = msgDiv.querySelector('.message-meta');
                        if (meta && !meta.querySelector('.edited-mark')) {
                            const mark = document.createElement('span');
                            mark.className = 'edited-mark';
                            mark.textContent = '(изменено)';
                            meta.appendChild(mark);
                        }
                    }
                } else {
                    alert('Ошибка редактирования');
                }
            } catch(e) { alert('Ошибка сети'); }
        }
        
        async function deleteMessage(messageId) {
            if (!confirm('Удалить сообщение?')) return;
            try {
                const res = await fetch('/delete_message', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ message_id: messageId })
                });
                const data = await res.json();
                if (data.success) {
                    const msgDiv = document.querySelector(`.message-wrapper[data-id='${messageId}']`);
                    if (msgDiv) msgDiv.remove();
                } else {
                    alert('Ошибка удаления');
                }
            } catch(e) { alert('Ошибка сети'); }
        }
        
        function copyText(text) {
            navigator.clipboard.writeText(text);
            showToast({username: 'Скопировано', text: text});
        }
        
        function addMessage(msg, silent = false) {
            const empty = msgContainer.querySelector('.empty-state');
            if (empty) empty.remove();
            const isOwn = msg.username === currentUsername;
            const wrapper = document.createElement('div');
            wrapper.className = 'message-wrapper' + (isOwn ? ' own' : '');
            wrapper.setAttribute('data-id', msg.id);
            if (!isOwn) {
                const ava = document.createElement('img');
                ava.className = 'message-avatar';
                ava.src = msg.avatar || '/static/default_avatar.png';
                ava.onerror = () => ava.style.display = 'none';
                wrapper.appendChild(ava);
            }
            const content = document.createElement('div');
            content.className = 'message-content';
            const bubble = document.createElement('div');
            bubble.className = 'message-bubble';
            if (!isOwn) {
                const name = document.createElement('div');
                name.className = 'sender-name';
                name.textContent = msg.username;
                bubble.appendChild(name);
            }
            const textDiv = document.createElement('div');
            textDiv.className = 'message-text';
            textDiv.textContent = msg.text;
            bubble.appendChild(textDiv);
            const meta = document.createElement('div');
            meta.className = 'message-meta';
            meta.innerHTML = `<span>${msg.timestamp}</span>${isOwn ? '<span class="double-check">✓✓</span>' : ''}`;
            if (msg.is_edited) {
                const mark = document.createElement('span');
                mark.className = 'edited-mark';
                mark.textContent = '(изменено)';
                meta.appendChild(mark);
            }
            bubble.appendChild(meta);
            const actions = document.createElement('div');
            actions.className = 'message-actions';
            if (isOwn) {
                const editBtn = document.createElement('span');
                editBtn.textContent = '✏️';
                editBtn.title = 'Редактировать';
                editBtn.onclick = (e) => { e.stopPropagation(); editMessage(msg.id, msg.text); };
                const delBtn = document.createElement('span');
                delBtn.textContent = '🗑️';
                delBtn.title = 'Удалить';
                delBtn.onclick = (e) => { e.stopPropagation(); deleteMessage(msg.id); };
                actions.append(editBtn, delBtn);
            }
            const copyBtn = document.createElement('span');
            copyBtn.textContent = '📋';
            copyBtn.title = 'Копировать';
            copyBtn.onclick = (e) => { e.stopPropagation(); copyText(msg.text); };
            actions.appendChild(copyBtn);
            bubble.appendChild(actions);
            content.appendChild(bubble);
            wrapper.appendChild(content);
            msgContainer.appendChild(wrapper);
            msgContainer.scrollTop = msgContainer.scrollHeight;
            
            if (!silent && !isOwn) {
                if (soundEnabled) playSound();
                if (document.visibilityState === 'visible') {
                    showToast(msg);
                } else {
                    showSystemNotification(msg);
                    startTitleFlashing();
                }
            }
        }
        
        async function fetchNew() {
            try {
                const res = await fetch(`/get_messages?chat_id=${chatId}&last_id=${lastId}`);
                const data = await res.json();
                if (data.messages?.length) {
                    data.messages.forEach(msg => addMessage(msg, false));
                    lastId = data.messages[data.messages.length-1].id;
                }
                document.getElementById('connection-status').style.opacity = '1';
            } catch {
                document.getElementById('connection-status').style.opacity = '0.5';
            } finally {
                timer = setTimeout(fetchNew, 2000);
            }
        }
        
        async function fetchTyping() {
            try {
                const res = await fetch(`/get_typing/${chatId}`);
                const users = await res.json();
                if (users.length) {
                    typingIndicator.textContent = users.join(', ') + ' печатает...';
                    typingIndicator.style.display = 'block';
                } else {
                    typingIndicator.style.display = 'none';
                }
            } catch(e) {}
            setTimeout(fetchTyping, 1500);
        }
        
        function sendTyping() {
            if (typingTimer) clearTimeout(typingTimer);
            fetch('/typing', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ chat_id: chatId })
            });
            typingTimer = setTimeout(() => {}, 1000);
        }
        
        async function send() {
            const text = msgInput.value.trim();
            if (!text || sending) return;
            sending = true;
            sendBtn.disabled = true;
            try {
                const res = await fetch('/send_message', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ chat_id: chatId, text })
                });
                const data = await res.json();
                if (data.success) {
                    msgInput.value = '';
                    clearTimeout(timer);
                    fetchNew();
                } else {
                    alert(data.error || 'Ошибка');
                }
            } catch (e) {
                alert('Ошибка сети');
            } finally {
                sending = false;
                sendBtn.disabled = false;
                msgInput.focus();
            }
        }
        
        (async () => {
            const res = await fetch(`/get_all_messages?chat_id=${chatId}`);
            const data = await res.json();
            if (data.messages?.length) {
                data.messages.forEach(msg => addMessage(msg, true));
                lastId = data.messages[data.messages.length-1].id;
            }
            fetchNew();
            fetchTyping();
        })();
        
        msgInput.addEventListener('input', sendTyping);
        sendBtn.addEventListener('click', send);
        msgInput.addEventListener('keypress', e => { if (e.key === 'Enter') send(); });
        window.addEventListener('beforeunload', () => {
            clearTimeout(timer);
            stopTitleFlashing();
        });
        
        setInterval(() => {
            fetch('/update_last_seen', { method: 'POST' });
        }, 30000);
        
        if ('serviceWorker' in navigator && 'PushManager' in window) {
            (async () => {
                try {
                    const registration = await navigator.serviceWorker.register('/sw.js');
                    const permission = await Notification.requestPermission();
                    if (permission === 'granted') {
                        const vapidPublicKey = "{{ vapid_public_key }}";
                        if (vapidPublicKey && vapidPublicKey !== "ВАШ_ПУБЛИЧНЫЙ_КЛЮЧ") {
                            function urlBase64ToUint8Array(base64String) {
                                const padding = '='.repeat((4 - base64String.length % 4) % 4);
                                const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
                                const rawData = window.atob(base64);
                                const outputArray = new Uint8Array(rawData.length);
                                for (let i = 0; i < rawData.length; ++i) {
                                    outputArray[i] = rawData.charCodeAt(i);
                                }
                                return outputArray;
                            }
                            const subscription = await registration.pushManager.subscribe({
                                userVisibleOnly: true,
                                applicationServerKey: urlBase64ToUint8Array(vapidPublicKey)
                            });
                            await fetch('/api/subscribe', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json'},
                                body: JSON.stringify(subscription)
                            });
                        }
                    }
                } catch(e) { console.error('Push subscription error:', e); }
            })();
        }
    })();
</script>
</body>
</html>
'''

SETTINGS_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=yes">
    <title>Настройки</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<div class="app-wrapper">
    <div class="app-header">
        <span style="font-weight: 500;">⚙️ Настройки</span>
        <button class="theme-toggle" id="theme-toggle">🌙</button>
    </div>
    <div class="settings-content">
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
        {% if success %}<div class="success" style="color: #2e7d32;">{{ success }}</div>{% endif %}
        <form method="POST" enctype="multipart/form-data">
            <div class="avatar-section">
                {% if avatar %}
                <img src="{{ avatar }}" class="avatar-preview" id="avatar-preview">
                {% else %}
                <img src="/static/default_avatar.png" class="avatar-preview" id="avatar-preview">
                {% endif %}
                <div>
                    <input type="file" name="avatar" accept="image/*" id="avatar-input" style="display: none;">
                    <button type="button" class="save-btn" style="padding: 8px 16px;" onclick="document.getElementById('avatar-input').click()">Загрузить</button>
                </div>
            </div>
            <div class="form-group"><label>Телефон</label><input name="phone" value="{{ phone }}" placeholder="+79001234567" required></div>
            <div class="form-group"><label>Имя пользователя</label><input name="username" value="{{ username }}" required></div>
            <div class="form-group"><label>О себе</label><textarea name="bio">{{ bio }}</textarea></div>
            <div class="form-group"><label>Дата рождения</label><input type="date" name="birthdate" value="{{ birthdate }}"></div>
            <div class="buttons">
                <button type="submit" class="save-btn">Сохранить</button>
                <a href="/" class="cancel-btn">Отмена</a>
            </div>
        </form>
    </div>
    <div class="bottom-nav">
        <a href="/" class="nav-item"><span class="nav-icon">💬</span><span>Чаты</span></a>
        <a href="/all_users" class="nav-item"><span class="nav-icon">👥</span><span>Все</span></a>
        <a href="/settings" class="nav-item active"><span class="nav-icon">⚙️</span><span>Настройки</span></a>
        <a href="/profile" class="nav-item"><span class="nav-icon">👤</span><span>Профиль</span></a>
    </div>
</div>
<script>
    const themeToggle = document.getElementById('theme-toggle');
    const currentTheme = localStorage.getItem('theme') || 'light';
    if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
    themeToggle.addEventListener('click', () => {
        document.body.classList.toggle('dark');
        localStorage.setItem('theme', document.body.classList.contains('dark') ? 'dark' : 'light');
        themeToggle.textContent = document.body.classList.contains('dark') ? '☀️' : '🌙';
    });
    document.getElementById('avatar-input').addEventListener('change', e => {
        const f = e.target.files[0];
        if (f) {
            const r = new FileReader();
            r.onload = ev => document.getElementById('avatar-preview').src = ev.target.result;
            r.readAsDataURL(f);
        }
    });
    setInterval(() => {
        fetch('/update_last_seen', { method: 'POST' });
    }, 30000);
</script>
</body>
</html>
'''

PROFILE_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=yes">
    <title>Профиль</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<div class="app-wrapper">
    <div class="app-header">
        <span style="font-weight: 500;">👤 Профиль</span>
        <button class="theme-toggle" id="theme-toggle">🌙</button>
    </div>
    <div class="content">
        <div class="profile-header">
            {% if avatar %}
            <img src="{{ avatar }}" class="profile-avatar">
            {% else %}
            <img src="/static/default_avatar.png" class="profile-avatar">
            {% endif %}
            <div class="profile-username">@{{ username }}</div>
            <div class="profile-phone">{{ phone }}</div>
            {% if bio %}<div class="profile-bio">{{ bio }}</div>{% endif %}
        </div>
        <div class="profile-field"><span class="field-label">Дата рождения</span><span>{{ birthdate or '—' }}</span></div>
        <div class="profile-field"><span class="field-label">Регистрация</span><span>{{ registered_at }}</span></div>
        <a href="/settings" class="edit-btn">Редактировать</a>
    </div>
    <div class="bottom-nav">
        <a href="/" class="nav-item"><span class="nav-icon">💬</span><span>Чаты</span></a>
        <a href="/all_users" class="nav-item"><span class="nav-icon">👥</span><span>Все</span></a>
        <a href="/settings" class="nav-item"><span class="nav-icon">⚙️</span><span>Настройки</span></a>
        <a href="/profile" class="nav-item active"><span class="nav-icon">👤</span><span>Профиль</span></a>
    </div>
</div>
<script>
    const themeToggle = document.getElementById('theme-toggle');
    const currentTheme = localStorage.getItem('theme') || 'light';
    if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
    themeToggle.addEventListener('click', () => {
        document.body.classList.toggle('dark');
        localStorage.setItem('theme', document.body.classList.contains('dark') ? 'dark' : 'light');
        themeToggle.textContent = document.body.classList.contains('dark') ? '☀️' : '🌙';
    });
    setInterval(() => {
        fetch('/update_last_seen', { method: 'POST' });
    }, 30000);
</script>
</body>
</html>
'''

ALL_USERS_TEMPLATE = r'''
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=yes">
    <title>Все пользователи</title>
    <style>''' + BASE_STYLE + r'''</style>
</head>
<body>
<div class="app-wrapper">
    <div class="app-header">
        <span style="font-weight: 500;">👥 Все зарегистрированные пользователи</span>
        <button class="theme-toggle" id="theme-toggle">🌙</button>
    </div>
    <div class="content">
        <div class="section-title">Всего: {{ users|length }}</div>
        {% for user in users %}
        <div class="user-item" style="display: flex; justify-content: space-between; align-items: center;">
            <div>
                <strong>{{ user.username }}</strong><br>
                <small>{{ user.phone }} | Зарегистрирован: {{ user.registered_at }}</small>
            </div>
            <a href="/start_chat/{{ user.id }}" class="save-btn" style="width: auto; padding: 6px 12px; margin: 0;">💬</a>
        </div>
        {% else %}
        <div class="empty-state">Нет пользователей</div>
        {% endfor %}
    </div>
    <div class="bottom-nav">
        <a href="/" class="nav-item"><span class="nav-icon">💬</span><span>Чаты</span></a>
        <a href="/all_users" class="nav-item active"><span class="nav-icon">👥</span><span>Все</span></a>
        <a href="/settings" class="nav-item"><span class="nav-icon">⚙️</span><span>Настройки</span></a>
        <a href="/profile" class="nav-item"><span class="nav-icon">👤</span><span>Профиль</span></a>
    </div>
</div>
<script>
    const themeToggle = document.getElementById('theme-toggle');
    const currentTheme = localStorage.getItem('theme') || 'light';
    if (currentTheme === 'dark') { document.body.classList.add('dark'); themeToggle.textContent = '☀️'; }
    themeToggle.addEventListener('click', () => {
        document.body.classList.toggle('dark');
        localStorage.setItem('theme', document.body.classList.contains('dark') ? 'dark' : 'light');
        themeToggle.textContent = document.body.classList.contains('dark') ? '☀️' : '🌙';
    });
    setInterval(() => fetch('/update_last_seen', { method: 'POST' }), 30000);
</script>
</body>
</html>
'''

# ---------- Создание Service Worker ----------
with open('static/sw.js', 'w', encoding='utf-8') as f:
    f.write('''
self.addEventListener('push', function(event) {
  const data = event.data.json();
  const options = {
    body: data.body,
    icon: data.icon || '/static/default_avatar.png',
    badge: '/static/default_avatar.png',
    vibrate: [200, 100, 200],
    data: {
      url: data.url || '/'
    }
  };
  event.waitUntil(
    self.registration.showNotification(data.title, options)
  );
});

self.addEventListener('notificationclick', function(event) {
  event.notification.close();
  event.waitUntil(
    clients.openWindow(event.notification.data.url)
  );
});
''')

# ---------- Запуск ----------
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)