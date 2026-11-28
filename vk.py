import os
import vk_api
import time
import re
import sys
import json
import threading
from datetime import datetime

from vk_api.bot_longpoll import VkBotLongPoll, VkBotEventType
from vk_api.utils import get_random_id

# --- НАСТРОЙКИ ---
TOKEN = os.getenv("BOT_TOKEN")
GROUP_ID = '207903951'

CHAT_WALL_NOTIFY = 2000000001
CHAT_WEEKLY_DIGEST = 2000000001
CHAT_ADMIN_REPORTS = 2000000005
CHAT_INFORMATORS = 2000000010
CHAT_LOG_MONTHLY = 2000000002

TAG = "#новости_RevolutionDance"
DB_FILE = "digest_content.txt"
STATS_FILE = "stats_db.json"
PLACE_FILE = "place_db.json"
FRACTIONS_FILE = "fractions.json"

def log(msg):
    timestamp = datetime.now().strftime('%H:%M:%S')
    print(f"[{timestamp}] {msg}", flush=True)

# --- СПИСОК ОБЯЗАТЕЛЬНЫХ ФРАКЦИЙ ---
REQUIRED_FRACTIONS = [
    "Племя Теней",
    "Грозовое племя",
    "Племя Ветра",
    "Речное племя",
    "Северный клан",
    "Клан Падающей Воды",
    "Объединённые Вольные Поселения",
    "Морское племя",
    "Племя Луны",
    "Племя Солнца",
    "Деревенские одиночки",
    "Эльфийские земли",
    "Шайка Разбитого Корабля",
    "Племя Неразгаданных Тайн",
    "Клан Ледяного Дождя",
    "Чернолесье",
    "Санта-Муэрте"
]
    
# --- БАЗЫ ДАННЫХ ---
def init_stats():
    if not os.path.exists(STATS_FILE) or os.path.getsize(STATS_FILE) == 0:
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump({"informers": {}, "journalists": {}}, f, ensure_ascii=False, indent=4)

def load_stats():
    init_stats()
    with open(STATS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_stats(stats):
    with open(STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=4)

def init_place_db():
    if not os.path.exists(PLACE_FILE) or os.path.getsize(PLACE_FILE) == 0:
        with open(PLACE_FILE, "w", encoding="utf-8") as f:
            json.dump({}, f, ensure_ascii=False, indent=4)

def load_place_db():
    init_place_db()
    with open(PLACE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_place_db(data):
    with open(PLACE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

def update_score(role, user_id, delta):
    stats = load_stats()
    uid_str = str(user_id)

    if uid_str not in stats[role]:
        stats[role][uid_str] = 0

    stats[role][uid_str] += delta
    if stats[role][uid_str] < 0:
        stats[role][uid_str] = 0

    save_stats(stats)
    return stats[role][uid_str]

def clear_role_stats(role):
    stats = load_stats()
    stats[role] = {}
    save_stats(stats)
    log(f"🗑️ Список [{role}] успешно очищен.")

def get_user_name(vk, user_id):
    try:
        res = vk.users.get(user_ids=user_id)
        if res:
            return f"{res[0]['first_name']} {res[0]['last_name']}"
    except Exception as e:
        log(f"Ошибка получения имени для {user_id}: {e}")
    return f"id{user_id}"


# Функция для получения списка участников из беседы
def get_chat_members(vk, peer_id):
    try:
        response = vk.messages.getConversationMembers(peer_id=peer_id)
        # Получаем список ID участников
        return [member['member_id'] for member in response['items']]
    except Exception as e:
        log(f"Ошибка получения списка участников из чата {peer_id}: {e}")
        return []

# Функция для удаления "мертвых душ" из файла
def cleanup_inactive_members(vk, peer_id):
    current_members = get_chat_members(vk, peer_id)
    if not current_members: 
        return
    
    place_data = load_place_db()
    
    if datetime.now().day in [1, 2, 3]:
        return    

    # Фильтруем базу: оставляем только тех, кто есть в списке участников ВК
    # Исключаем тех, кого в беседе уже нет
    new_data = {uid: data for uid, data in place_data.items() if int(uid) in current_members}
    
    if len(new_data) != len(place_data):
        save_place_db(new_data)
        log(f"🧹 Автономная очистка: удалено {len(place_data) - len(new_data)} записей (пользователей нет в беседе).")

# Воркер, который работает в фоне
# Воркер, который работает в фоне и чистит базу ровно в 00:00
def cleanup_worker(vk):
    log("🧹 Воркер автономной очистки базы запущен (режим 00:00)")
    last_cleaned_date = -1 # Переменная, чтобы не очистить дважды за одну полночь
    
    while True:
        try:
            now = datetime.now()
            
            # Проверяем: полночь (00:00) и мы еще не чистили сегодня
            if now.hour == 0 and now.minute == 0 and last_cleaned_date != now.day:
                last_cleaned_date = now.day
                cleanup_inactive_members(vk, CHAT_INFORMATORS)
            
            # Спим 30 секунд, чтобы не грузить процессор, 
            # но при этом не пропустить момент 00:00
            time.sleep(30)
            
        except Exception as e:
            log(f"Ошибка в cleanup_worker: {e}")
            time.sleep(60)


# --- НОВОЕ: РАЗБОР ЦЕЛИ ПО reply / forward / mention ---
def get_forwarded_user_id(msg):
    fwd = msg.get('fwd_messages', [])
    if fwd:
        for item in fwd:
            if item.get('from_id'):
                return item['from_id']
    return None

def get_target_user_id(raw_text, msg, default_user_id=None):
    # Если нужно, чтобы при использовании /place [ID] бот ПРИОРИТЕТНО брал ID из текста,
    # а не из реплая, переставьте extract_user_id на первое место.
    
    extracted = extract_user_id(raw_text)
    if extracted:
        return extracted
        
    if msg.get('reply_message'):
        rid = msg['reply_message'].get('from_id')
        if rid:
            return rid

    fwd_id = get_forwarded_user_id(msg)
    if fwd_id:
        return fwd_id

    return default_user_id

# --- НОРМАЛИЗАЦИЯ ---
def _norm_text(s):
    s = s.lower().strip().replace("\r", "").replace("\n", "")
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"[^\wа-яё0-9\s-]", "", s, flags=re.IGNORECASE)
    return s

def normalize_fraction(fraction_str):
    if not fraction_str:
        return "Не указана"

    fr = _norm_text(fraction_str)

    if os.path.exists(FRACTIONS_FILE):
        try:
            with open(FRACTIONS_FILE, "r", encoding="utf-8") as f:
                fractions_data = json.load(f)

            for correct_name, aliases in fractions_data.items():
                correct_norm = _norm_text(correct_name)

                if fr == correct_norm:
                    return correct_name.strip()

                for alias in aliases:
                    alias_norm = _norm_text(alias)
                    if fr == alias_norm:
                        return correct_name.strip()

            for correct_name, aliases in fractions_data.items():
                for alias in aliases:
                    alias_norm = _norm_text(alias)
                    if len(alias_norm) >= 4 and re.search(rf"(?<!\w){re.escape(alias_norm)}(?!\w)", fr):
                        return correct_name.strip()

        except Exception as e:
            log(f"Ошибка чтения файла фракций: {e}")

    return fraction_str.strip()

def get_custom_month_name(month_index, uppercase=False):
    months_lower = ["январь", "февраль", "март", "апрель", "май", "июнь",
                    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
    months_upper = ["ЯНВАРЬ", "ФЕВРАЛЬ", "МАРТ", "АПРЕЛЬ", "МАЙ", "ИЮНЬ",
                    "ИЮЛЬ", "АВГУСТ", "СЕНТЯБРЬ", "ОКТЯБРЬ", "НОЯБРЬ", "ДЕКАБРЬ"]
    idx = (month_index - 1) % 12
    return months_upper[idx] if uppercase else months_lower[idx]

def get_current_season(month_index):
    idx = (month_index - 1) % 12 + 1
    if idx in [12, 1, 2]:
        return "Зима"
    elif idx in [3, 4, 5]:
        return "Весна"
    elif idx in [6, 7, 8]:
        return "Лето"
    else:
        return "Осень"

# --- ТЕКСТЫ ---
def build_list_text(vk, role_key, title_role, month_offset=0):
    stats = load_stats()
    role_data = stats.get(role_key, {})
    sorted_users = sorted(role_data.items(), key=lambda x: x[1], reverse=True)

    now = datetime.now()
    month_name = get_custom_month_name(now.month + month_offset)
    year_display = now.year if (now.month + month_offset > 0) else now.year - 1

    text = f"Новости {title_role} ({month_name} {year_display})\n"
    if not sorted_users:
        text += "Список пока пуст."
        return text

    for idx, (uid, score) in enumerate(sorted_users, 1):
        name = get_user_name(vk, int(uid))
        text += f"{idx}. [https://vk.com/id{uid}|{name}] - {score}\n"
    return text.strip()

def build_individual_score_text(vk, role_key, title_role, user_id):
    stats = load_stats()
    role_data = stats.get(role_key, {})
    uid_str = str(user_id)

    now = datetime.now()
    month_name = get_custom_month_name(now.month)
    name = get_user_name(vk, user_id)
    score = role_data.get(uid_str, 0)

    return f"⭐ Статистика {title_role} ({month_name} {now.year}):\n[https://vk.com/id{user_id}|{name}] - {score} баллов."

def build_place_list_text(vk):
    data = load_place_db()
    if not data:
        return "📋 Списки отметившихся пока пусты."

    now = datetime.now()
    season_name = get_current_season(now.month)

    fractions_map = {}
    for uid, info in data.items():
        raw_frac = info.get("fraction", "Не указана")
        frac = normalize_fraction(raw_frac)
        fractions_map.setdefault(frac, []).append((uid, info))

    text = f"📋 Список отметившихся ({season_name} {now.year}):\n\n"

    for frac_name in sorted(fractions_map.keys(), key=lambda x: x.lower()):
        text += f"💫 {frac_name.upper()}\n"
        members = fractions_map[frac_name]

        for idx, (uid, info) in enumerate(members, 1):
            name = info.get("name", f"id{uid}")
            custom_id = info.get("custom_id", uid)
            text += f"{idx}. [https://vk.com/id{uid}|{name}] ({custom_id})\n"

    total_count = len(data)
    text += f"\nВсего отписалось информаторов: {total_count}."

    return text.strip()






def build_place_no_list_text(vk):
    try:
        # Получаем участников именно беседы информаторов.
        response = vk.messages.getConversationMembers(
            peer_id=CHAT_INFORMATORS
        )

        # Загружаем отметки /place.
        place_data = load_place_db()

        # Оставляем пользователей, которых нет в базе отметок.
        # Сообщества и бот (отрицательные ID) в список не попадают.
        missing_ids = sorted({
            member["member_id"]
            for member in response.get("items", [])
            if member["member_id"] > 0
            and str(member["member_id"]) not in place_data
        })

        if not missing_ids:
            return "✅ Все участники беседы информаторов оставили отметку в /place."

        # Имена берём из ответа со списком участников.
        profiles = {
            profile["id"]: (
                f"{profile.get('first_name', '')} "
                f"{profile.get('last_name', '')}"
            ).strip()
            for profile in response.get("profiles", [])
        }

        lines = ["📋 Не оставили отметку в /place:\n"]

        for index, uid in enumerate(missing_ids, 1):
            name = profiles.get(uid) or get_user_name(vk, uid)
            lines.append(f"{index}. [id{uid}|{name}]")

        lines.append(f"\nВсего не отписалось: {len(missing_ids)}.")

        return "\n".join(lines)

    except Exception as e:
        log(f"Ошибка формирования списка неотписавшихся: {e}")
        return (
            "❌ Не удалось получить список неотписавшихся. "
            "Подробности — в журнале бота."
        )













def extract_user_id(text):
    if not text:
        return None

    match = re.search(r'\[id(\d+)\|', text)
    if match:
        return int(match.group(1))

    match = re.search(r'@id(\d+)', text)
    if match:
        return int(match.group(1))

    match = re.search(r'\bid(\d+)\b', text)
    if match:
        return int(match.group(1))

    digits = re.findall(r'\d+', text)
    if digits:
        return int(digits[0])
    return None

def send(vk, peer_id, text, att=None, kbd=None, fwd_cmid=None, from_peer=None):
    try:
        params = {
            'peer_id': int(peer_id),
            'message': text,
            'attachment': att,
            'random_id': get_random_id()
        }
        if kbd:
            params['keyboard'] = json.dumps(kbd, ensure_ascii=False)
        if fwd_cmid and from_peer:
            params['forward'] = json.dumps({
                'peer_id': int(from_peer),
                'conversation_message_ids': [int(fwd_cmid)],
                'is_reply': False
            }, ensure_ascii=False)
        return vk.messages.send(**params)
    except Exception as e:
        log(f"Ошибка отправки: {e}")
        return None

def get_report_keyboard(user_id, source_peer_id):
    return {
        "inline": True,
        "buttons": [[
            {
                "action": {
                    "type": "callback",
                    "label": "✅ Взять в работу",
                    "payload": {"type": "accept", "uid": user_id, "sid": source_peer_id}
                },
                "color": "positive"
            },
            {
                "action": {
                    "type": "callback",
                    "label": "❌ Отмена",
                    "payload": {"type": "decline", "uid": user_id, "sid": source_peer_id}
                },
                "color": "negative"
            }
        ]]
    }

# --- ПРОЧИЕ ПРОЦЕДУРЫ ---
def kick_unregistered_users(vk):
    try:
        log("🚨 Начинается процедура зачистки не отписавшихся информаторов...")

        journalists_ids = set()
        try:
            members = vk.messages.getConversationMembers(peer_id=CHAT_ADMIN_REPORTS)
            for profile in members.get('profiles', []):
                journalists_ids.add(profile['id'])
        except Exception as e:
            log(f"Не удалось получить участников чата журналистов: {e}")

        registered_data = load_place_db()
        registered_ids = {int(uid) for uid in registered_data.keys()}

        try:
            bot_info = vk.groups.getById()
            bot_id = -bot_info[0]['id']
            group_raw_id = bot_info[0]['id']
        except:
            bot_id = 0
            group_raw_id = 0

        white_list = journalists_ids.union(registered_ids)
        if bot_id:
            white_list.add(bot_id)
        if group_raw_id:
            white_list.add(group_raw_id)

        inf_chat_members = vk.messages.getConversationMembers(peer_id=CHAT_INFORMATORS)

        send(vk, CHAT_INFORMATORS, "⚙️ Началась ночная проверка информаторов. Те, кто не оставил отметку в /place, будут исключены из беседы. У вас есть возможность вернуться в беседу, но только после разговора с главным администратором группы.")
        
        kicked_count = 0
        kicked_names = []

        for item in inf_chat_members.get('items', []):
            member_id = item.get('member_id')

            if member_id > 0 and member_id not in white_list:
                if item.get('is_admin'):
                    continue

                user_name = get_user_name(vk, member_id)
                log(f"⚠️ Исключаю: {user_name} (id{member_id}) — нет отметки в /place")

                try:
                    vk.messages.removeChatUser(chat_id=CHAT_INFORMATORS - 2000000000, user_id=member_id)
                    kicked_count += 1
                    kicked_names.append(f"[https://vk.com/id{member_id}|{user_name}]")
                    time.sleep(2.0)
                except Exception as ex:
                    log(f"Не удалось исключить id{member_id}: {ex}")

        report_msg = f"🧹 Автоматическая зачистка завершена!\nИсключено пользователей: {kicked_count}\n"
        if kicked_names:
            report_msg += "Список кикнутых:\n" + "\n".join(f"- {name}" for name in kicked_names)
        else:
            report_msg += "Все информаторы вовремя прошли проверку."

        send(vk, CHAT_INFORMATORS, "⚙️ Ночная проверка завершена. Те, кто не оставил отметку, были исключены из беседы.")
        send(vk, CHAT_LOG_MONTHLY, f"📋 ОТЧЕТ О СЕЗОННОЙ ЧИСТКЕ ЧАТА ИНФОРМАТОРОВ:\n\n{report_msg}")
        log(f"✅ Зачистка окончена. Кикнуто: {kicked_count}")

    except Exception as e:
        log(f"Критическая ошибка в блоке зачистки: {e}")

def build_fraction_need_text():
    data = load_place_db()

    if not data:
        return "📋 Нет данных по фракциям."

    fractions_count = {}
    for uid, info in data.items():
        frac = normalize_fraction(info.get("fraction", "Не указана"))
        fractions_count[frac] = fractions_count.get(frac, 0) + 1

    required_set = set(REQUIRED_FRACTIONS)

    missing_3 = []
    missing_2 = []
    missing_1 = []
    completed = []
    optional_with_users = []

    for frac in REQUIRED_FRACTIONS:
        count = fractions_count.get(frac, 0)

        if count >= 3:
            completed.append(f"{frac}")
        elif count == 2:
            missing_1.append(f"{frac}")
        elif count == 1:
            missing_2.append(f"{frac}")
        else:
            missing_3.append(f"{frac}")

    for frac, count in fractions_count.items():
        if frac not in required_set and count > 0:
            optional_with_users.append(f"{frac} ({count} чел)")

    text = "📌 Отчёт по фракциям:\n\n"

    text += "💫 Фракции, в которых не хватает 3 человек:\n"
    text += ", ".join(missing_3) if missing_3 else "—"
    text += "\n\n"

    text += "💫 Фракции, в которых не хватает 2 человек:\n"
    text += ", ".join(missing_2) if missing_2 else "—"
    text += "\n\n"

    text += "💫 Фракции, в которых не хватает 1 человека:\n"
    text += ", ".join(missing_1) if missing_1 else "—"
    text += "\n\n"

    text += "💫 Укомплектованные обязательные фракции:\n"
    text += ", ".join(completed) if completed else "—"
    text += "\n\n"

    text += "💫 Необязательные фракции, но с информаторами:\n"
    text += ", ".join(optional_with_users) if optional_with_users else "—"

    return text

def delete_user_messages_in_chat(vk, peer_id, target_id, command_cmid=None):
    try:
        conv = vk.messages.getHistory(peer_id=peer_id, count=200)
        items = conv.get('items', [])

        cmids_to_delete = []
        for m in items:
            if m.get('from_id') == target_id:
                cmid = m.get('conversation_message_id')
                if cmid:
                    cmids_to_delete.append(cmid)

        if command_cmid:
            cmids_to_delete.append(command_cmid)

        if cmids_to_delete:
            unique_cmids = sorted(set(cmids_to_delete))
            try:
                vk.messages.delete(peer_id=peer_id, cmids=unique_cmids, delete_for_all=1)
            except Exception:
                vk.messages.delete(peer_id=peer_id, cmids=','.join(str(x) for x in unique_cmids), delete_for_all=1)
            return len(unique_cmids)
    except Exception as e:
        log(f"Ошибка удаления сообщений пользователя {target_id}: {e}")
    return 0

def make_digest(vk, target_chat, clear_file=True):
    if not os.path.exists(DB_FILE) or os.path.getsize(DB_FILE) == 0:
        if not clear_file:
            send(vk, target_chat, "⚠️ Файл дайджеста пуст.")
        return
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if content:
            header = "⚠️ ТЕСТ ГЛАВНЫЕ НОВОСТИ НЕДЕЛИ:" if not clear_file else "ГЛАВНЫЕ НОВОСТИ НЕДЕЛИ:"
            full_msg = f"{header}\n\n{content}\n\n[https://vk.com/revolution_sensation|Подписаться на СМИ Revolution Dance]"
            send(vk, target_chat, full_msg)

            if clear_file:
                open(DB_FILE, "w", encoding="utf-8").close()
                log("✅ Еженедельный дайджест отправлен и очищен.")
            else:
                log("🔍 Тестовый дайджест отправлен.")
    except Exception as e:
        log(f"Ошибка дайджеста: {e}")

def force_clear_single_role(vk, role):
    try:
        now = datetime.now()
        month_name = get_custom_month_name(now.month, uppercase=True)

        if role == "informers":
            list_text = build_list_text(vk, "informers", "информаторов")
            send(vk, CHAT_INFORMATORS, f"Внимание! Сделан подсчет новостей:\n{list_text}")
            send(vk, CHAT_LOG_MONTHLY, f"📢 Внеплановые баллы информаторов за {month_name}\n{list_text}")
            clear_role_stats("informers")

        elif role == "journalists":
            list_text = build_list_text(vk, "journalists", "журналистов")
            send(vk, CHAT_ADMIN_REPORTS, f"Внимание! Сделан подсчет новостей:\n{list_text}")
            send(vk, CHAT_LOG_MONTHLY, f"📢 Внеплановые баллы журналистов за {month_name}\n{list_text}")
            clear_role_stats("journalists")

        log(f"✅ Досрочный раздельный сброс для [{role}] успешно выполнен.")
    except Exception as e:
        log(f"Ошибка при досрочном сбросе роли {role}: {e}")

def make_monthly_report(vk):
    try:
        log("📊 Начало формирования планового ежемесячного отчета...")
        list_inf = build_list_text(vk, "informers", "информаторов", month_offset=-1)
        list_jur = build_list_text(vk, "journalists", "журналистов", month_offset=-1)

        send(vk, CHAT_INFORMATORS, f"Внимание! Сделан итоговый подсчет новостей за прошлый месяц:\n{list_inf}")
        send(vk, CHAT_ADMIN_REPORTS, f"Внимание! Сделан итоговый подсчет новостей за прошлый месяц:\n{list_jur}")

        now = datetime.now()
        month_name = get_custom_month_name(now.month - 1, uppercase=True)

        msg_log = f"📢 ИТОГОВЫЕ БАЛЛЫ ЗА {month_name}:\n\n📢 Баллы информаторов:\n{list_inf}\n\n📢 Баллы журналистов:\n{list_jur}"
        send(vk, CHAT_LOG_MONTHLY, msg_log)

        clear_role_stats("informers")
        clear_role_stats("journalists")
        log("✅ Ежемесячный отчет успешно разослан.")
    except Exception as e:
        log(f"Ошибка при создании планового отчета: {e}")

# --- WATCHDOG ---
def watchdog(vk):
    last_digest_day = -1
    last_monthly_report_month = -1
    last_check_day = -1
    last_kick_day = -1
    log("⏰ Воркер проверки времени запущен")

    while True:
        try:
            now = datetime.now()
            TARGET_HOUR = 4
            TARGET_MINUTE = 0

            if (now.weekday() == 0 and
                now.hour == TARGET_HOUR and
                now.minute == TARGET_MINUTE and
                last_digest_day != now.day):

                last_digest_day = now.day
                make_digest(vk, CHAT_WEEKLY_DIGEST, clear_file=True)

            if (now.day == 1 and
                now.hour == TARGET_HOUR and
                now.minute == TARGET_MINUTE and
                last_monthly_report_month != now.month):

                last_monthly_report_month = now.month
                make_monthly_report(vk)

            if (now.day == 1 and now.month in [1, 3, 6, 9] and
                now.hour == TARGET_HOUR and now.minute == TARGET_MINUTE and
                last_check_day != now.day):

                last_check_day = now.day
                save_place_db({})

                alert_text = "🔔 @all Проверка информаторов! Просьба отписаться каждого о своём местонахождении по шаблону:\n\n/place Айди Фракция\nДалее прикрепите скриншот страницы «Мой кот/Моя кошка»\n\nФракцию можно писать как кратко, так и полностью!\nОтписываться можно как в ЛС группы, так и в данную беседу!\nВ случае отсутствия отписи вы будете исключены ночью 3 числа месяца."

                send(vk, CHAT_INFORMATORS, alert_text)
                send(vk, CHAT_LOG_MONTHLY, f"📢 Сезонная проверка запущена в чате информаторов!\nТекст: {alert_text}")

            if (now.day == 3 and now.month in [1, 3, 6, 9] and
                now.hour == TARGET_HOUR and now.minute == TARGET_MINUTE and
                last_kick_day != now.day):

                last_kick_day = now.day
                kick_unregistered_users(vk)

            time.sleep(30)
        except Exception as e:
            log(f"Ошибка в watchdog: {e}")
            time.sleep(10)

def start():
    log("🚀 ПОПЫТКА ЗАПУСКА...")
    init_stats()
    init_place_db()

    if not TOKEN:
        log("❌ ОШИБКА: Токен не найден!")
        return

    vk_session = vk_api.VkApi(token=TOKEN)
    vk = vk_session.get_api()

    # Запуск watchdog (твой существующий таймер)
    timer_thread = threading.Thread(target=watchdog, args=(vk,), daemon=True)
    timer_thread.start()

    # --- ВОТ ЭТУ СТРОКУ ДОБАВЛЯЕМ (автономная чистка) ---
    cleanup_thread = threading.Thread(target=cleanup_worker, args=(vk,), daemon=True)
    cleanup_thread.start()
    # ----------------------------------------------------

    while True:
        try:
            lp = VkBotLongPoll(vk_session, GROUP_ID)
            log("✅ БОТ УСПЕШНО ПОДКЛЮЧЕН К LONGPOLL")

            for event in lp.listen():
                if event.type == VkBotEventType.MESSAGE_NEW:
                    msg = event.obj.message
                    raw_text = msg.get('text', '')
                    text = raw_text.lower().strip()
                    peer_id = msg.get('peer_id')
                    user_id = msg.get('from_id')
                    cmid = msg.get('conversation_message_id')
                    reply_msg = msg.get('reply_message')

                    if text == '/id':
                        send(vk, peer_id, f"ID чата: {peer_id}")

                    elif text == '/test':
                        make_digest(vk, CHAT_ADMIN_REPORTS, clear_file=False)

                    elif text == '/help':
                        help_msg = (
                            "⚙️ Справка по командам для информаторов:\n\n"
                            "ПРЕДЛОЖКА:\n"
                            "/report [текст и картинки] - предложить новость.\n\n"
                            "СТАТИСТИКА:\n"
                            "/list - посмотреть топ баллов информаторов.\n"
                            "/indlist - узнать свои личные баллы.\n\n"
                            "ПЕРЕПИСЬ О ПРЕБЫВАНИИ:\n"
                            "/place [Айди] [Фракция] [скриншот] - отметиться.\n\n"
                            "РАЗВЛЕЧЕНИЯ:\n"
                            "/кусь [упоминание/ответ] - укусить пользователя."
                        )
                        send(vk, peer_id, help_msg)

                    elif text == '/helpj':
                        help_msg = (
                            "⚙️ ПОЛНЫЙ СПИСОК КОМАНД БОТА:\n\n"
                            "ПРОСМОТР СПИСКОВ:\n"
                            "/list - баллы информаторов за месяц.\n"
                            "/listj - баллы журналистов за месяц.\n"
                            "/indlist - личные баллы информаторов.\n"
                            "/indlistj личные баллы журналистов.\n\n"
                            "РУЧНОЕ УПРАВЛЕНИЕ БАЛЛАМИ:\n"
                            "/plus1 [упоминание/ответ] - добавить 1 балл себе или кому-то.\n"
                            "/minus1 [упоминание/ответ] - вычесть 1 балл у себя или у кого-то.\n"
                            "💡 (В чате журналистов баллы идут журналистам, в остальных - информаторам)\n\n"
                            "СБРОС И ОБНУЛЕНИЕ БАЛЛОВ:\n"
                            "/list_stop - досрочно закрыть информаторов.\n"
                            "/listj_stop - досрочно закрыть журналистов.\n\n"
                            "ПЕРЕПИСЬ (/place):\n"
                            "/place [Айди] [Фракция] [скриншот] [упоминание/ответ] - запись в базу пребытий.\n"
                            "/check_place - полный список отписавшихся по фракциям.\n"
                            "/check_place_no - список тех, кто не оставил отметку.\n"
                            "/check_stats - посмотреть, каких информаторов не хватает.\n\n"
                            "МОДЕРАЦИЯ И ДЕЙСТВИЯ:\n"
                            "/ban [упоминание/ответ] - исключить нарушителя из беседы.\n"
                            "/кусь [упоминание/ответ] - шуточный кусь.\n"
                            "/id - узнать ID текущей беседы.\n"
                            "/test - выслать тестовый дайджест новостей."
                        )
                        send(vk, peer_id, help_msg)

                    elif text == '/check_place':
                        place_msg = build_place_list_text(vk)
                        send(vk, peer_id, place_msg)

                    elif text == '/check_place_no':
                        place_no_msg = build_place_no_list_text(vk)
                        send(vk, peer_id, place_no_msg)

                    elif text == '/check_stats':
                        msg_text = build_fraction_need_text()
                        send(vk, peer_id, msg_text)

                    elif text.startswith('/place'):
                        parts = raw_text.split(maxsplit=2)
                        if len(parts) < 3:
                            send(vk, peer_id, "⚠️ Ошибка! Заполните команду строго по шаблону:\n/place Айди Фракция")
                            continue

                        user_custom_id = parts[1].strip()
                        raw_fraction_part = parts[2].strip()

                        # --- ИСПРАВЛЕННАЯ ЛОГИКА ---
                        # 1. Сначала ищем @упоминание в тексте
                        mention_match = re.search(r'\[id(\d+)\|.+?\]', raw_text)
                        
                        if mention_match:
                            target_id = int(mention_match.group(1))
                        elif reply_msg:
                            target_id = reply_msg.get('from_id')
                        else:
                            target_id = user_id 
                        # ---------------------------

                        # Очищаем фракцию от любых упоминаний, чтобы они не попали в БД
                        fraction_clean = re.sub(r'\[id\d+\|.+?\]', '', raw_fraction_part)
                        fraction_clean = re.sub(r'@[a-zA-Z0-9]+', '', fraction_clean).strip()

                        user_fraction = normalize_fraction(fraction_clean)
                        user_name = get_user_name(vk, target_id)

                        place_data = load_place_db()
                        place_data[str(target_id)] = {
                            "name": user_name,
                            "custom_id": user_custom_id,
                            "fraction": user_fraction,
                            "time": datetime.now().strftime('%d.%m.%Y %H:%M')
                        }
                        save_place_db(place_data)

                        send(vk, peer_id, f"✅ Отметка принята! Пользователь [https://vk.com/id{target_id}|{user_name}] внесен в список.")

                        log_entry = f"📦 Пользователь [https://vk.com/id{target_id}|{user_name}] оставил отметку:\nID: {user_custom_id}\nФракция: {user_fraction}\nВремя: {datetime.now().strftime('%d.%m.%Y %H:%M')}"
                        send(vk, CHAT_LOG_MONTHLY, log_entry)

                    elif text.startswith('/кусь'):
                        target_id = None
                        if reply_msg:
                            target_id = reply_msg.get('from_id')
                        else:
                            target_id = extract_user_id(raw_text)

                        author_name = get_user_name(vk, user_id)

                        if target_id and target_id != user_id:
                            target_name = get_user_name(vk, target_id)
                            bite_msg = f"🐱 Пользователь [https://vk.com/id{user_id}|{author_name}] смачно куснул пользователя [https://vk.com/id{target_id}|{target_name}] за самое непристойное место! 🐾"
                        else:
                            bite_msg = f"😼 Пользователь [https://vk.com/id{user_id}|{author_name}] запутался в лапах и укусил сам себя! 🐾"

                        send(vk, peer_id, bite_msg)

                    elif text.startswith('/ban'):
                        target_id = None
                        if reply_msg:
                            target_id = reply_msg.get('from_id')
                        else:
                            target_id = extract_user_id(raw_text)

                        if not target_id:
                            send(vk, peer_id, "⚠️ Ответьте на сообщение нарушителя или укажите его id/ссылку.")
                            continue

                        try:
                            if int(peer_id) > 2000000000:
                                chat_id_to_kick = int(peer_id) - 2000000000
                                target_name = get_user_name(vk, target_id)
                                author_name = get_user_name(vk, user_id)

                                send(vk, CHAT_LOG_MONTHLY, f"🚫 Лог модерации: [https://vk.com/id{user_id}|{author_name}] кикнул [https://vk.com/id{target_id}|{target_name}] из чата {peer_id}")

                                deleted_count = delete_user_messages_in_chat(vk, peer_id, target_id, command_cmid=cmid)
                                log(f"Удалено сообщений: {deleted_count} для пользователя {target_id}")

                                vk.messages.removeChatUser(chat_id=chat_id_to_kick, user_id=target_id)

                            else:
                                send(vk, peer_id, "⚠️ Эта команда работает только в беседах.")
                        except Exception as ex:
                            log(f"Не удалось забанить пользователя {target_id}: {ex}")
                            send(vk, peer_id, "❌ Не удалось исключить пользователя (возможно, бот не админ).")


                    elif text.startswith('/plus1') or text.startswith('/minus1'):
                        is_plus = text.startswith('/plus1')
                        delta = 1 if is_plus else -1
                        command_len = 6 if is_plus else 7

                        role = "journalists" if int(peer_id) == CHAT_ADMIN_REPORTS else "informers"
                        role_title = "журналисту" if role == "journalists" else "информатору"

                        target_text = raw_text[command_len:].strip()
                        target_id = get_target_user_id(target_text, msg, default_user_id=user_id)
                        if not target_id:
                            target_id = user_id

                        new_score = update_score(role, target_id, delta)
                        t_name = get_user_name(vk, target_id)

                        action_text = "начислен +1 балл" if is_plus else "вычтен 1 балл"
                        send(vk, peer_id, f"⭐ Пользователю [https://vk.com/id{target_id}|{t_name}] ({role_title}) {action_text}. Всего баллов: {new_score}")

                    elif text == '/list':
                        list_msg = build_list_text(vk, "informers", "информаторов")
                        send(vk, peer_id, list_msg)

                    elif text == '/listj':
                        list_msg = build_list_text(vk, "journalists", "журналистов")
                        send(vk, peer_id, list_msg)

                    elif text == '/indlist':
                        ind_msg = build_individual_score_text(vk, "informers", "информатора", user_id)
                        send(vk, peer_id, ind_msg)

                    elif text == '/indlistj':
                        ind_msg = build_individual_score_text(vk, "journalists", "журналиста", user_id)
                        send(vk, peer_id, ind_msg)

                    elif text == '/list_stop':
                        send(vk, peer_id, "⚠️ Вызван досрочный сброс списка ИНФОРМАТОРОВ. Формирую отчеты...")
                        force_clear_single_role(vk, "informers")

                    elif text == '/listj_stop':
                        send(vk, peer_id, "⚠️ Вызван досрочный сброс списка ЖУРНАЛИСТОВ. Формирую отчеты...")
                        force_clear_single_role(vk, "journalists")

                    elif text.startswith('/report'):
                        report_text = msg.get('text')[7:].strip()
                        if not report_text:
                            continue

                        user_info = vk.users.get(user_ids=user_id)[0]
                        full_name = f"{user_info['first_name']} {user_info['last_name']}"

                        send(vk, CHAT_ADMIN_REPORTS, "📢 @all НОВЫЙ ПОСТ!", fwd_cmid=cmid, from_peer=peer_id)
                        send(vk, CHAT_ADMIN_REPORTS,
                             f"Прислали новость, информатор: [https://vk.com/id{user_id}|{full_name}]",
                             kbd=get_report_keyboard(user_id, peer_id))

                        send(vk, peer_id, "✅ Ваша новость отправлена журналистам!")

                elif event.type == VkBotEventType.MESSAGE_EVENT:
                    payload = event.obj.get('payload')
                    target_user = payload.get('uid')
                    target_chat = payload.get('sid')
                    admin_id = event.obj.user_id

                    u_info = vk.users.get(user_ids=f"{target_user},{admin_id}")
                    inf_full_name = "Информатор"
                    jur_full_name = "Журналист"

                    for u in u_info:
                        if u['id'] == target_user:
                            inf_full_name = f"{u['first_name']} {u['last_name']}"
                        if u['id'] == admin_id:
                            jur_full_name = f"{u['first_name']} {u['last_name']}"

                    if payload.get('type') == "accept":
                        resp = f"✅ [https://vk.com/id{target_user}|{inf_full_name}], новость взята в работу!"
                        status = "В РАБОТЕ"

                        inf_score = update_score("informers", target_user, 1)
                        jur_score = update_score("journalists", admin_id, 1)

                        log(f"Начислены баллы: Информатор {target_user} ({inf_score}), Journalist {admin_id} ({jur_score})")
                    else:
                        resp = f"❌ [https://vk.com/id{target_user}|{inf_full_name}], к сожалению, новость отменена!"
                        status = "ОТМЕНЕНО"

                    try:
                        vk.messages.sendMessageEventAnswer(
                            event_id=event.obj.event_id,
                            user_id=event.obj.user_id,
                            peer_id=event.obj.peer_id
                        )
                    except Exception as e:
                        log(f"Ошибка ответа на Callback: {e}")

                    send(vk, target_chat, resp)

                    try:
                        new_text = f"Статус: {status}\nИнформатор: [https://vk.com/id{target_user}|{inf_full_name}]\nЖурналист: [https://vk.com/id{admin_id}|{jur_full_name}]"
                        vk.messages.edit(
                            peer_id=event.obj.peer_id,
                            conversation_message_id=event.obj.conversation_message_id,
                            message=new_text
                        )
                    except Exception as e:
                        log(f"Ошибка редактирования: {e}")

                elif event.type == VkBotEventType.WALL_POST_NEW:
                    p = event.obj.get('wallpost') or event.obj
                    p_text = p.get('text', '')
                    post_id = f"{p['owner_id']}_{p['id']}"

                    send(vk, CHAT_WALL_NOTIFY, "📢 Новый пост в группе!", f"wall{post_id}")

                    if TAG in p_text:
                        clean = p_text.replace(TAG, "").strip()
                        sentences = re.split(r'(?<=[.!?])\s+', clean)
                        short = " ".join(sentences[:2]).strip() or "Новый пост"
                        entry = f"💢 {short} [https://vk.com/wall{post_id}|Подробнее]\n\n"

                        try:
                            with open(DB_FILE, "a", encoding="utf-8") as f:
                                f.write(entry)
                            log(f"✅ Запись добавлена в дайджест: {short}")
                        except Exception as e:
                            log(f"Ошибка записи дайджеста на диск: {e}")

        except Exception as e:
            log(f"Внимание! Ошибка в основном LongPoll цикле: {e}")
            time.sleep(5)

if __name__ == "__main__":
    start()
