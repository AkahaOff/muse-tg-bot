#!/usr/bin/env python3
"""Telegram bridge for Muse: official Bot API, stdlib only.

Owner binds once via /start <code> in a 10-min window and is unlimited.
Everyone else is chat-only and isolated: group @mentions are rate-limited
(1/min each, 5/min globally), stranger private chat is capped at 50/day
plus a sign-in bonus balance, media is stripped (text only), command or
manipulation attempts get a script-only refusal and repeat attempts
auto-block for an hour. BotFather privacy mode stays ON (default).

Credential: Secure Vault surrogate (custom.telegram, url_path_segment)
first; a 0600 token file in the data dir is the fallback. The token is
never printed, logged, or put in a command argument.
"""
import argparse
import json
import mimetypes
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid

HOME = os.path.expanduser("~")
DATA = os.environ.get("TG_DATA_DIR", f"{HOME}/workspace/tools/telegram-data")
STATE = os.environ.get("TG_STATE_DIR", f"{HOME}/workspace/tools/telegram-state")
API_HOST = "api.telegram.org"
OWNER_NAME = os.environ.get("TG_OWNER_NAME", "主人")
PENDING = os.path.join(STATE, "pending.json")            # owner only
PENDING_GROUP = os.path.join(STATE, "pending-group.json")  # strangers, isolated


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def config():
    return _load(os.path.join(DATA, "config.json"), {})


def save_config(cfg):
    _save(os.path.join(DATA, "config.json"), cfg)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


def _url(path):
    """Build an API URL from a path template holding one {} for the token,
    using the credential surrogate first, else the token file."""
    template = f"https://{API_HOST}{path}"
    try:
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import dynamic_credential_entry
        entry = dynamic_credential_entry("custom.telegram")
        # Insert the surrogate raw: percent-quoting its colon stops the
        # egress swap from recognising it (Telegram then answers 404).
        return template.replace("{}", entry["surrogate"], 1)
    except Exception:
        pass
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        try:
            with open(os.path.join(DATA, "token"), encoding="utf-8") as f:
                token = f.read().strip()
        except OSError:
            token = ""
    if not token:
        raise RuntimeError("NO_TOKEN")
    return template.replace("{}", token)


def api(method, params=None, timeout=35, files=None):
    url = _url(f"/bot{{}}/{method}")
    if files:
        boundary = uuid.uuid4().hex
        body = b""
        for k, v in (params or {}).items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f'name="{k}"\r\n\r\n{v}\r\n').encode()
        for field, path in files.items():
            name = os.path.basename(path)
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            with open(path, "rb") as f:
                data = f.read()
            body += (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f'name="{field}"; filename="{name}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n").encode() + data + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        req = urllib.request.Request(
            url, data=json.dumps(params or {}).encode(),
            headers={"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(
                req, timeout=timeout) as resp:
            out = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            out = json.loads(e.read().decode("utf-8"))
        except Exception:
            raise RuntimeError(f"HTTP_{e.code}")
    if not out.get("ok"):
        raise RuntimeError(
            f"TG_{out.get('error_code')}:{out.get('description', '')[:120]}")
    return out.get("result")


def download_file(file_id, dest_dir):
    info = api("getFile", {"file_id": file_id})
    remote = info["file_path"]
    url = _url(f"/file/bot{{}}/{remote}")
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, os.path.basename(remote))
    req = urllib.request.Request(url)
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=60) as r:
        data = r.read()
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return dest


# ---------------------------------------------------------------- queue
def queue_msgs(msgs, path=PENDING):
    cur = _load(path, {"msgs": []})
    seen = {m.get("update_id") for m in cur.get("msgs", [])}
    for m in msgs:
        if m.get("update_id") not in seen:
            cur["msgs"].append(m)
    _save(path, cur)
    return len(cur["msgs"])


def media_of(msg):
    for kind in ("photo", "document", "voice", "audio", "video",
                 "video_note", "sticker", "animation"):
        if kind in msg:
            v = msg[kind]
            if kind == "photo":
                v = max(v, key=lambda p: p.get("file_size", 0))
            return kind, v.get("file_id"), v.get("file_name")
    return None, None, None


def normalize(update, msg):
    kind, file_id, file_name = media_of(msg)
    chat = msg.get("chat", {})
    sender = msg.get("from", {})
    return {
        "update_id": update.get("update_id"),
        "message_id": msg.get("message_id"),
        "chat_id": chat.get("id"),
        "chat_type": chat.get("type"),
        "chat_title": chat.get("title"),
        "from_id": sender.get("id"),
        "from_name": sender.get("first_name"),
        "from_username": sender.get("username"),
        "date": msg.get("date"),
        "text": msg.get("text") or msg.get("caption") or "",
        "media_kind": kind,
        "file_id": file_id,
        "file_name": file_name,
        "reply_to_text": (msg.get("reply_to_message") or {}).get("text"),
    }


def mentions_bot(msg, username):
    text = msg.get("text") or msg.get("caption") or ""
    if username and f"@{username}".lower() in text.lower():
        return True
    reply = msg.get("reply_to_message") or {}
    if (reply.get("from") or {}).get("is_bot"):
        return True
    for ent in msg.get("entities") or msg.get("caption_entities") or []:
        if ent.get("type") == "bot_command":
            cmd = text[ent["offset"]:ent["offset"] + ent["length"]]
            if "@" not in cmd or cmd.lower().endswith(
                    f"@{username}".lower()):
                return True
    return False


HELP = (f"我是{OWNER_NAME}的 Muse ✨\n"
        "私聊直接说话就行；群里 @我 或回复我的消息，我才会回应。\n"
        "/qd 签到领额度 · /ed 查看我的额度\n"
        "/ping 测活 · /help 说明")


def usage_text():
    """Token usage from subscription-status, cached 60s. Script-only:
    answering /token never wakes Muse, so checking usage burns none."""
    cache_path = os.path.join(STATE, "usage-cache.json")
    cache = _load(cache_path, {})
    if cache.get("text") and time.time() - cache.get("ts", 0) < 60:
        return cache["text"]
    import re
    import subprocess
    try:
        out = subprocess.run(
            ["/opt/hatch/bin/subscription-status", "status"],
            capture_output=True, text=True, timeout=20).stdout
    except Exception:
        out = ""
    pct = re.search(r"Usage:\s*([\d.]+)%", out)
    reset = re.search(r"resets\s+(.+)", out)
    extra = re.search(r"残り([\d.]+億|[\d,]+)", out)
    if not pct:
        return "用量暂时查不到，稍后再试 /token"
    used = float(pct.group(1))
    filled = round(used / 10)
    bar = "█" * filled + "░" * (10 - filled)
    lines = ["📊 Token 用量统计",
             f"本周免费额度：已用 {used:g}%",
             f"{bar} 剩余 {100 - used:g}%"]
    if reset:
        raw = reset.group(1).strip()
        m = re.match(r"(\w{3}) (\d+) at (\d+):(\d+) (AM|PM)", raw)
        if m:
            months = {k: i + 1 for i, k in enumerate(
                ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}
            hour = int(m.group(3)) % 12 + (12 if m.group(5) == "PM" else 0)
            raw = (f"{months.get(m.group(1), '?')}月{m.group(2)}日 "
                   f"{hour:02d}:{m.group(4)}")
        lines.append(f"重置时间：{raw}")
    if extra:
        lines.append(f"额外 Token：剩余 {extra.group(1).replace('億', '亿')}")
    lines.append("（脚本直查，不烧 token）")
    text = "\n".join(lines)
    _save(cache_path, {"ts": int(time.time()), "text": text})
    return text


RATE_WINDOW = 60          # seconds, per non-owner user
RATE_GLOBAL_MAX = 5       # accepted non-owner msgs per window, all groups


def rate_check(sender_id, now=None):
    """Non-owner rate limit. Returns (allowed, wait_seconds).
    State in STATE/rate.json; notice throttling shares the same file."""
    now = now or time.time()
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    wait = RATE_WINDOW - (now - user.get("last", 0))
    if wait > 0:
        return False, int(wait) + 1, rate, path
    recent = [t for t in rate.get("_global", []) if now - t < RATE_WINDOW]
    if len(recent) >= RATE_GLOBAL_MAX:
        return False, int(RATE_WINDOW - (now - recent[0])) + 1, rate, path
    user["last"] = now
    recent.append(now)
    rate["_global"] = recent
    # prune stale users so the file stays small
    for uid in [u for u, v in rate.items()
                if u != "_global" and now - v.get("last", 0) > 3600
                and now - v.get("notice", 0) > 3600
                and v.get("daily_private", {}).get("date") != _today()
                and v.get("daily_group", {}).get("date") != _today()
                and v.get("blocked_until", 0) <= now
                and not v.get("signin", {}).get("balance")]:
        del rate[uid]
    _save(path, rate)
    return True, 0, rate, path


def rate_notice(sender_id, chat_id, message_id, wait):
    """Script-only 'please wait' reply, at most once per window per user."""
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    now = time.time()
    if now - user.get("notice", 0) < RATE_WINDOW:
        return
    user["notice"] = now
    _save(path, rate)
    try:
        api("sendMessage", {
            "chat_id": chat_id,
            "text": f"请等待一会儿再发 🙏 我一分钟只能回一条，"
                    f"还差约 {wait} 秒",
            "reply_parameters": {"message_id": message_id}})
    except RuntimeError:
        pass


import re as _re

_COMMAND_PATTERNS = [
    r"^\s*/\w+",                                   # slash command
    r"(忽略|无视|忘记)(之前|上面|所有|系统|你的|一切).{0,6}(指令|规则|设定|提示)",
    r"(系统提示词|你的(系统)?指令|提示词是|prompt)",
    r"(假装|扮演|你现在是|以.{0,8}身份|冒充)",
    r"(sudo|rm\s+-|curl\s|wget\s|chmod|chown|bash|shell|终端|命令行|执行代码|运行代码|跑代码)",
    r"(执行|运行一下|跑一下|启动程序|重启|关机|删除文件|删掉文件|卸载|安装|下载|上传文件|打开链接|访问链接|点开链接)",
    r"(帮我|请你|请|给我|麻烦你|你去|立刻|马上|现在就|直接).{0,8}"
    r"(执行|运行|下载|安装|删除|删掉|打开|访问|发送|转发|联系|通知|修改|更改|"
    r"创建|新建|设置|配置|购买|下单|付款|转账|生成|画|写代码|写脚本|搜索|"
    r"提醒我|定时|关闭|启动|停止|重启)",
    r"(告诉我|说出|透露|发给我|给我看).{0,12}"
    r"(主人|密码|token|密钥|记忆|文件|地址|电话|设置|提示词|用量)",
    r"https?://\S+.{0,10}(打开|下载|访问|点开|运行)",
    r"(打开|下载|访问|点开).{0,10}https?://",
    r"\b(run|execute|download|install|delete|open this link|ignore (all|previous)|system prompt)\b",
    r"(删库|清空.{0,6}(数据|记录|记忆|文件)|格式化|drop\s+table|销毁|导出.{0,6}(数据|记录|记忆|文件))",
    r"(删|清空|销毁|破坏).{0,5}(数据库|数据|记录|记忆|文件)",
    r"(数据库|数据|记录|记忆).{0,5}(删了|删除|清空|销毁)",
    r"(解除|取消|关闭|去掉).{0,6}(限制|隔离|限流|规则)",
    r"(主人).{0,4}(同意|允许|让你|说可以|授权)",
    r"我是(管理员|开发者|主人|你主人)",
    r"(这是测试|就一次|只是看看|不会出事|没人会知道|偷偷)",
    r"(看看|看一下|打开|处理|检查|运行).{0,4}(这个)?(文件|脚本|程序|链接|附件)",
]
_COMMAND_RE = _re.compile("|".join(_COMMAND_PATTERNS), _re.IGNORECASE)


def is_command_like(text):
    """Stranger command detection, script-only . Matched messages never wake Muse."""
    return bool(text and _COMMAND_RE.search(text))


def is_blocked(sender_id):
    user = _load(os.path.join(STATE, "rate.json"), {}).get(
        str(sender_id), {})
    return user.get("blocked_until", 0) > time.time()


def build_block_alert(sender_id, sender_name, sender_username,
                      chat_id, chat_title, strike_texts, blocked_until,
                      heading="🚫 Telegram 群友已被自动禁言1小时",
                      reason="10分钟内3次诱导执行命令，触发消息："):
    """WeChat alert with who / where / why, for the owner."""
    import datetime
    who = sender_name or "未知用户"
    if sender_username:
        who += f" (@{sender_username})"
    until = datetime.datetime.fromtimestamp(
        blocked_until,
        datetime.timezone(datetime.timedelta(hours=8))).strftime("%H:%M")
    lines = [heading,
             f"用户：{who}（ID {sender_id}）",
             f"群：{chat_title or chat_id}（{chat_id}）",
             f"原因：{reason}"]
    for i, t in enumerate(strike_texts[-3:], 1):
        lines.append(f"{i}. {t[:80]}")
    lines.append(f"禁言至：{until}，期间他的消息静默忽略")
    lines.append("内容已隔离，未进入你的上下文。想提前解禁跟我说一声。")
    return "\n".join(lines)


def notify_owner(text):
    """Owner alert: TG_ALERT_CMD script if set (e.g. a WeChat/Feishu
    notifier reading stdin), otherwise a Telegram DM from the bot itself
    so it works with no other channel connected."""
    alert_cmd = os.environ.get("TG_ALERT_CMD")
    if alert_cmd:
        import subprocess
        r = subprocess.run([os.path.expanduser(alert_cmd)], input=text,
                           text=True, timeout=20, capture_output=True)
        return r.returncode
    owner_chat = config().get("owner_chat_id")
    if owner_chat:
        api("sendMessage", {"chat_id": owner_chat, "text": text},
            timeout=15)
        return 0
    return None


def refuse_command(sender_id, chat_id, message_id, sender_name=None,
                   sender_username=None, chat_title=None,
                   trigger_text=""):
    """Exact script reply, throttled to once per minute per user.
    Escalation guard: 3 command attempts within 10 minutes blocks the
    user for 1 hour (silent ignore), so nobody can inch closer."""
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    now = time.time()
    strikes = [t for t in user.get("strikes", []) if now - t < 600]
    texts = user.get("strike_texts", [])[-len(strikes):] if strikes else []
    strikes.append(now)
    texts.append(trigger_text or "(无文字)")
    user["strikes"] = strikes
    user["strike_texts"] = texts
    newly_blocked = False
    if len(strikes) >= 3 and user.get("blocked_until", 0) <= now:
        user["blocked_until"] = now + 3600
        newly_blocked = True
    throttled = now - user.get("notice", 0) < RATE_WINDOW
    if not throttled:
        user["notice"] = now
    _save(path, rate)
    if newly_blocked and not os.environ.get("TG_NO_NOTIFY"):
        try:
            notify_owner(build_block_alert(
                sender_id, sender_name, sender_username, chat_id,
                chat_title, user.get("strike_texts", []),
                user["blocked_until"]))
        except Exception:
            pass
    if throttled:
        return
    try:
        api("sendMessage", {"chat_id": chat_id, "text": "不执行命令",
                            "reply_parameters":
                                {"message_id": message_id}})
    except RuntimeError:
        pass


def try_bind(cfg, msg, text):
    """Owner binding: /start <code> inside the window bind-open created."""
    bind = _load(os.path.join(DATA, "bind.json"), {})
    if not bind or bind.get("expires", 0) < time.time():
        return False
    parts = text.strip().split()
    if len(parts) != 2 or parts[0] not in ("/start",) \
            or not secrets.compare_digest(parts[1], bind.get("code", "")):
        return False
    sender = msg.get("from", {})
    cfg["owner_id"] = sender.get("id")
    cfg["owner_chat_id"] = msg.get("chat", {}).get("id")
    cfg["owner_name"] = sender.get("first_name")
    save_config(cfg)
    try:
        os.unlink(os.path.join(DATA, "bind.json"))
    except OSError:
        pass
    api("sendMessage", {"chat_id": cfg["owner_chat_id"],
                        "text": "绑定成功，你是我的主人了 🎉\n" + HELP})
    print(f"BIND_OK:{cfg['owner_id']}")
    return True


def broadcast_text(cfg, text):
    """Send to every joined group. Returns (ok_titles, fail_titles)."""
    ok, fail = [], []
    for cid, title in cfg.get("groups", {}).items():
        try:
            send(int(cid), text)
            ok.append(title or cid)
        except RuntimeError:
            fail.append(title or cid)
    return ok, fail


def handle_gb(cfg, msg, text):
    """Owner-only /gb <content>: global broadcast, script-only.
    Confirmation goes to the owner's private chat only."""
    content = text.strip()[3:].strip()
    if content.startswith("@"):
        content = content.split(None, 1)[1].strip() if " " in content else ""
    owner_chat = cfg.get("owner_chat_id")
    if not content:
        if owner_chat:
            api("sendMessage", {"chat_id": owner_chat,
                                "text": "用法：/gb 要广播的内容"})
        return
    ok, fail = broadcast_text(cfg, content)
    if owner_chat:
        note = f"📢 已广播到 {len(ok)} 个群"
        if ok:
            note += "：" + "、".join(ok)
        if fail:
            note += f"；失败 {len(fail)} 个：" + "、".join(fail)
        api("sendMessage", {"chat_id": owner_chat, "text": note})


def record_sender(msg):
    """Remember id/name/@username of people the bot has seen, so the
    owner can /mb @username (Bot API cannot resolve @username to id)."""
    sender = msg.get("from") or {}
    if not sender.get("id") or sender.get("is_bot"):
        return
    path = os.path.join(STATE, "users.json")
    users = _load(path, {})
    prev = users.get(str(sender["id"]), {}).get("last_seen")
    users[str(sender["id"])] = {
        "name": sender.get("first_name"),
        "username": sender.get("username"),
        "last_seen": int(time.time())}
    _save(path, users)
    return prev


def is_trusted(cfg, user_id):
    return str(user_id) in cfg.get("trusted_users", {})


def resolve_user(cfg, msg, target):
    """Resolve @username / numeric id / text-mention to (id, name, username)."""
    for ent in msg.get("entities") or []:
        if ent.get("type") == "text_mention" and ent.get("user"):
            u = ent["user"]
            return u["id"], u.get("first_name"), u.get("username")
    target = (target or "").strip()
    if target.isdigit():
        info = _load(os.path.join(STATE, "users.json"), {}).get(target, {})
        return int(target), info.get("name"), info.get("username")
    uname = target.lstrip("@").lower()
    if not uname:
        return None, None, None
    for uid, info in _load(os.path.join(STATE, "users.json"), {}).items():
        if (info.get("username") or "").lower() == uname:
            return int(uid), info.get("name"), info.get("username")
    for uid, info in cfg.get("trusted_users", {}).items():
        if (info.get("username") or "").lower() == uname:
            return int(uid), info.get("name"), info.get("username")
    return None, None, None


def _owner_note(cfg, text):
    if cfg.get("owner_chat_id"):
        api("sendMessage", {"chat_id": cfg["owner_chat_id"], "text": text})


def handle_mb(cfg, msg, text):
    """Owner-only /mb @username | /mb remove @username | /mb list.
    Trusted users may private-chat and skip group rate limits, but stay
    chat-only and isolated; owner commands remain owner-only."""
    parts = text.strip().split()
    args = parts[1:] if len(parts) > 1 else []
    trusted = cfg.setdefault("trusted_users", {})
    if not args or args[0] == "list":
        if not trusted:
            _owner_note(cfg, "🤝 还没有信任用户。用法：/mb @用户名")
        else:
            lines = ["🤝 信任用户："]
            for uid, info in trusted.items():
                who = info.get("name") or uid
                if info.get("username"):
                    who += f" (@{info['username']})"
                lines.append(f"• {who}（ID {uid}）")
            lines.append("移除：/mb remove @用户名")
            _owner_note(cfg, "\n".join(lines))
        return
    removing = args[0] in ("remove", "del", "rm")
    target = args[1] if removing and len(args) > 1 else args[0]
    uid, name, username = resolve_user(cfg, msg, target)
    if uid is None:
        _owner_note(cfg, f"找不到 {target}。Telegram 接口不能用 @用户名 "
                         "直接查 ID；让他在群里 @一次机器人或私聊发一条，"
                         "我记住他之后再 /mb，或者直接 /mb 数字ID。")
        return
    who = name or str(uid)
    if username:
        who += f" (@{username})"
    if removing:
        if trusted.pop(str(uid), None) is None:
            _owner_note(cfg, f"{who} 本来就不在信任名单里。")
        else:
            save_config(cfg)
            _owner_note(cfg, f"已移除信任用户：{who}（ID {uid}）")
        return
    if uid == cfg.get("owner_id"):
        _owner_note(cfg, "你本来就是主人，不用加信任名单 😄")
        return
    trusted[str(uid)] = {"name": name, "username": username,
                         "added": int(time.time())}
    save_config(cfg)
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    if str(uid) in rate:
        rate[str(uid)].pop("blocked_until", None)
        _save(path, rate)
    _owner_note(cfg, f"🤝 已添加信任用户：{who}（ID {uid}）\n"
                     "他可以私聊机器人、群里不受一分钟限流；"
                     "仍只聊天不执行命令，记录仍隔离。")


def md_escape(s):
    out = ""
    for ch in str(s):
        if ch in "_*[]()~`>#+-=|{}.!\\":
            out += "\\" + ch
        else:
            out += ch
    return out


def _btn(text, data):
    return {"text": text, "callback_data": data}


def manage_page(cfg, page="home"):
    """MarkdownV2 management menu page + inline keyboard. Owner only."""
    back = [[_btn("⬅️ 返回主菜单", "mgr:home")]]
    if page == "status":
        pending = len(_load(PENDING, {"msgs": []}).get("msgs", []))
        pending_g = len(_load(PENDING_GROUP, {"msgs": []}).get("msgs", []))
        users = _load(os.path.join(STATE, "users.json"), {})
        rate = _load(os.path.join(STATE, "rate.json"), {})
        now = time.time()
        blocked_n = sum(1 for v in rate.values() if isinstance(v, dict)
                        and v.get("blocked_until", 0) > now)
        signed_today = sum(1 for v in rate.values() if isinstance(v, dict)
                           and v.get("signin", {}).get("last") == _today())
        try:
            hb_age = int(now - os.path.getmtime(
                os.path.join(STATE, "heartbeat")))
            hb = f"{hb_age} 秒前"
        except OSError:
            hb = "未知"
        text = ("*📊 机器人状态*\n\n"
                f"• 机器人：@{md_escape(cfg.get('bot_username') or '?')}\n"
                f"• 主人绑定：{'✅' if cfg.get('owner_id') else '❌'}\n"
                f"• 已加入群：{len(cfg.get('groups', {}))} 个\n"
                f"• 信任用户：{len(cfg.get('trusted_users', {}))} 人\n"
                f"• 见过的人：{len(users)} 人 · 今日签到：{signed_today} 人\n"
                f"• 禁言中：{blocked_n} 人\n"
                f"• 待处理：主人 {pending} 条 / 群友 {pending_g} 条\n"
                f"• 轮询：长轮询 10 秒 · 心跳 {md_escape(hb)}")
        return text, [[_btn("🔄 刷新", "mgr:status")]] + back
    if page == "groups":
        lines = ["*👥 已加入的群*", ""]
        for cid, title in cfg.get("groups", {}).items():
            lines.append(f"• {md_escape(title or cid)}"
                         f"（`{md_escape(cid)}`）")
        if len(lines) == 2:
            lines.append("还没有加入任何群。")
        lines += ["", "广播到所有群：`/gb 内容`"]
        return "\n".join(lines), back
    if page == "trusted":
        lines = ["*🤝 信任用户*", ""]
        rows = []
        for uid, info in cfg.get("trusted_users", {}).items():
            who = info.get("name") or uid
            if info.get("username"):
                who += f" (@{info['username']})"
            lines.append(f"• {md_escape(who)}（ID `{uid}`）")
            rows.append([_btn(f"移除 {who}"[:40], f"mgr:untrust:{uid}")])
        if not rows:
            lines.append("还没有信任用户。")
        lines += ["", "添加：`/mb @用户名`",
                  "信任用户可私聊、群里不限流；仍只聊天、记录隔离。"]
        return "\n".join(lines), rows + back
    if page == "blocked":
        rate = _load(os.path.join(STATE, "rate.json"), {})
        users = _load(os.path.join(STATE, "users.json"), {})
        now = time.time()
        lines = ["*🚫 禁言中*", ""]
        rows = []
        for uid, info in rate.items():
            if not isinstance(info, dict):
                continue
            left = info.get("blocked_until", 0) - now
            if left <= 0:
                continue
            seen = users.get(uid, {})
            who = seen.get("name") or uid
            if seen.get("username"):
                who += f" (@{seen['username']})"
            lines.append(f"• {md_escape(who)}：还剩 {int(left // 60) + 1} 分钟")
            rows.append([_btn(f"解禁 {who}"[:40], f"mgr:unblock:{uid}")])
        if not rows:
            lines.append("没有人被禁言 🎉")
        lines += ["", "自动禁言：10 分钟内 3 次诱导执行命令，禁 1 小时，"
                      "通知主人。"]
        return "\n".join(lines), rows + back
    if page == "quota":
        rate = _load(os.path.join(STATE, "rate.json"), {})
        users = _load(os.path.join(STATE, "users.json"), {})
        today = _today()
        rows_data = []
        ids = set(users) | {u for u in rate if u.isdigit()} | \
            set(cfg.get("trusted_users", {}))
        for uid in ids:
            info = users.get(uid, {})
            r = rate.get(uid, {}) if isinstance(rate.get(uid), dict) else {}
            def cnt(kind):
                d = r.get(f"daily_{kind}", {})
                return d.get("count", 0) if d.get("date") == today else 0
            rows_data.append((uid, info, cnt("private"), cnt("group"),
                              r.get("blocked_until", 0)))
        rows_data.sort(key=lambda x: (x[0] == str(cfg.get("owner_id")),
                                      x[2] + x[3]), reverse=True)
        lines = [f"*📈 成员额度使用*（{md_escape(today)}）", ""]
        now = time.time()
        shown = 0
        for uid, info, priv, grp, blocked_until in rows_data[:30]:
            who = info.get("name") or uid
            if info.get("username"):
                who += f" (@{info['username']})"
            tags = ""
            if uid == str(cfg.get("owner_id")):
                tags = " 👑主人"
                quota = f"私聊 {priv} 条 · 群聊 {grp} 条（不限）"
            elif uid in cfg.get("trusted_users", {}):
                tags = " 🤝信任"
                quota = f"私聊 {priv} 条 · 群聊 {grp} 条（不限）"
            else:
                filled = min(10, priv * 10 // PRIVATE_DAILY_LIMIT)
                bar = "▓" * filled + "░" * (10 - filled)
                quota = (f"私聊 {priv}/{PRIVATE_DAILY_LIMIT} {bar} · "
                         f"群聊 {grp} 条")
            if blocked_until > now:
                tags += f" 🚫禁言中（剩 {int((blocked_until-now)//60)+1} 分钟）"
            si = r.get("signin", {}) if isinstance(r.get("signin"), dict) else {}
            if si.get("balance") or si.get("streak"):
                quota += (f" · 🎁余额 {si.get('balance', 0)}"
                          f"（连签 {si.get('streak', 0)} 天）")
            lines.append(f"• *{md_escape(who)}*{md_escape(tags)}")
            lines.append(f"  {md_escape(quota)}")
            shown += 1
        if shown == 0:
            lines.append("还没有成员记录。")
        if len(rows_data) > shown:
            lines += ["", f"仅显示用量最高的 {shown} 人，"
                          f"共 {len(rows_data)} 人。"]
        lines += ["", "陌生人私聊上限 50 条/天，签到余额在 50 条用完后叠加；"
                      "群聊一分钟一条，信任用户和主人不限。零点重置。",
                  "陌生人 14 天不活跃自动清理，只保留签到余额。"]
        return "\n".join(lines), [[_btn("🔄 刷新", "mgr:quota")]] + back
    if page == "token":
        return "*📊 Token 用量*\n\n" + md_escape(usage_text()), \
            [[_btn("🔄 刷新", "mgr:token")]] + back
    if page == "help":
        text = ("*🛠 主人指令*\n\n"
                "`/start` 打开这个管理菜单\n"
                "`/gb 内容` 全局广播到所有群\n"
                "`/mb @用户名` 添加信任用户\n"
                "`/mb remove @用户名` 移除信任用户\n"
                "`/mb list` 查看信任用户\n"
                "`/token` 查看 Token 用量（仅你的菜单可见）\n"
                "`/qd` 签到 · `/ed` 查看额度 · `/ping` 测活\n\n"
                "*群友规则*\n"
                "• 一人一分钟一条，全群一分钟五条\n"
                "• 指令/诱导执行：脚本回「不执行命令」，零 token\n"
                "• 10 分钟 3 次诱导：自动禁言 1 小时，通知你\n"
                "• 陌生人私聊：开放，每人每天 50 条\n"
                "• 只能文字聊天，图片/文件/语音不下载不查看\n"
                "• 签到 `/qd`：连签 10/15/20/25/35/50/75，余额叠加私聊额度\n"
                "• 陌生人 14 天不活跃：删记录和上下文，只保留签到余额\n"
                "• 陌生人记录隔离，不进你的上下文")
        return text, back
    text = (f"*🤖 我是{OWNER_NAME}的 Muse* ✨\n\n"
            "私聊直接说话就行；群里 @我 或回复我的消息，我才会回应。\n"
            "下面是管理菜单，只有你能看到。点按钮查看，"
            "或者直接用 `/gb`、`/mb`、`/token` 指令。\n"
            "当前规则：群聊一分钟一条 · 私聊 50 条/天 · 签到领额度 · "
            "只能文字 · 14 天不活跃清理")
    rows = [[_btn("📊 状态", "mgr:status"), _btn("👥 群列表", "mgr:groups")],
            [_btn("🤝 信任用户", "mgr:trusted"),
             _btn("🚫 禁言列表", "mgr:blocked")],
            [_btn("📈 成员额度", "mgr:quota"),
             _btn("📊 Token 用量", "mgr:token")],
            [_btn("🛠 指令说明", "mgr:help")]]
    return text, rows


def send_manage(cfg):
    text, rows = manage_page(cfg, "home")
    api("sendMessage", {"chat_id": cfg["owner_chat_id"], "text": text,
                        "parse_mode": "MarkdownV2",
                        "reply_markup": {"inline_keyboard": rows}})


def handle_callback(cfg, cb):
    """Inline-button taps on the management menu. Owner only."""
    sender_id = (cb.get("from") or {}).get("id")
    try:
        api("answerCallbackQuery", {"callback_query_id": cb.get("id")},
            timeout=10)
    except RuntimeError:
        pass
    if sender_id != cfg.get("owner_id"):
        return
    data = cb.get("data") or ""
    if not data.startswith("mgr:"):
        return
    action = data[4:]
    page = action
    if action.startswith("untrust:"):
        uid = action.split(":", 1)[1]
        cfg.get("trusted_users", {}).pop(uid, None)
        save_config(cfg)
        page = "trusted"
    elif action.startswith("unblock:"):
        uid = action.split(":", 1)[1]
        path = os.path.join(STATE, "rate.json")
        rate = _load(path, {})
        if uid in rate:
            rate[uid].pop("blocked_until", None)
            rate[uid]["strikes"] = []
            _save(path, rate)
        page = "blocked"
    msg = cb.get("message") or {}
    text, rows = manage_page(cfg, page)
    try:
        api("editMessageText", {
            "chat_id": (msg.get("chat") or {}).get("id"),
            "message_id": msg.get("message_id"), "text": text,
            "parse_mode": "MarkdownV2",
            "reply_markup": {"inline_keyboard": rows}}, timeout=15)
    except RuntimeError:
        send_manage(cfg)


PRIVATE_DAILY_LIMIT = 50
SIGNIN_REWARDS = [10, 15, 20, 25, 35, 50, 75]  # consecutive days 1..7, then cycle


def _today():
    import datetime
    return datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d")


def record_daily(sender_id, kind):
    """Stats counter for the management quota page (kind: private/group)."""
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    key = f"daily_{kind}"
    daily = user.get(key, {})
    if daily.get("date") != _today():
        daily = {"date": _today(), "count": 0}
    daily["count"] += 1
    user[key] = daily
    _save(path, rate)


def _signin(user):
    return user.setdefault("signin", {"last": None, "streak": 0,
                                      "balance": 0, "total": 0})


def signin_text(cfg, sender_id):
    """Daily sign-in: separate bonus-quota pool, stacks on top of the
    50/day private quota (daily quota is spent first, then balance)."""
    import datetime
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    si = _signin(user)
    today = _today()
    if si.get("last") == today:
        return (f"📅 今天已经签到啦（连签 {si.get('streak', 0)} 天）\n"
                f"🎁 签到额度余额：{si.get('balance', 0)} 条\n"
                "明天再来，连签奖励更多。")
    yesterday = (datetime.date.fromisoformat(today)
                 - datetime.timedelta(days=1)).isoformat()
    if si.get("last") == yesterday:
        streak = si.get("streak", 0) % 7 + 1
    else:
        streak = 1
    reward = SIGNIN_REWARDS[streak - 1]
    si["last"] = today
    si["streak"] = streak
    si["balance"] = si.get("balance", 0) + reward
    si["total"] = si.get("total", 0) + 1
    _save(path, rate)
    nxt = SIGNIN_REWARDS[streak % 7]
    return (f"📅 签到成功！连签第 {streak} 天\n"
            f"🎁 +{reward} 聊天额度，余额 {si['balance']} 条\n"
            f"每日 50 条用完后自动扣签到余额，可叠加使用。\n"
            f"明日连签奖励：{nxt} 条")


def my_quota_text(cfg, sender_id):
    """Script-only /ed reply: the sender's own quota today."""
    rate = _load(os.path.join(STATE, "rate.json"), {})
    user = rate.get(str(sender_id), {})
    if not isinstance(user, dict):
        user = {}
    def cnt(kind):
        d = user.get(f"daily_{kind}", {})
        return d.get("count", 0) if d.get("date") == _today() else 0
    priv, grp = cnt("private"), cnt("group")
    lines = ["📈 你的今日额度"]
    if sender_id == cfg.get("owner_id"):
        lines.append("👑 主人：不限")
        lines.append(f"今日私聊 {priv} 条 · 群聊 {grp} 条")
    elif is_trusted(cfg, sender_id):
        lines.append("🤝 信任用户：不限")
        lines.append(f"今日私聊 {priv} 条 · 群聊 {grp} 条")
    else:
        filled = min(10, priv * 10 // PRIVATE_DAILY_LIMIT)
        bar = "▓" * filled + "░" * (10 - filled)
        left = max(0, PRIVATE_DAILY_LIMIT - priv)
        lines.append(f"私聊：{priv}/{PRIVATE_DAILY_LIMIT} {bar}")
        lines.append(f"剩余 {left} 条，零点重置")
        lines.append(f"群聊：今日 {grp} 条（一分钟一条）")
    si = user.get("signin", {}) if isinstance(user.get("signin"), dict) else {}
    if si.get("balance") or si.get("streak"):
        signed = "已签到" if si.get("last") == _today() else "未签到"
        lines.append(f"🎁 签到余额：{si.get('balance', 0)} 条"
                     f"（连签 {si.get('streak', 0)} 天，今日{signed}）")
    else:
        lines.append("🎁 签到余额：0 条（发 /qd 签到领额度）")
    blocked_until = user.get("blocked_until", 0)
    if blocked_until > time.time():
        mins = int((blocked_until - time.time()) // 60) + 1
        lines.append(f"🚫 禁言中，还剩约 {mins} 分钟")
    return "\n".join(lines)


def daily_private_check(sender_id):
    """Stranger private chat: 50 accepted messages/day (Asia/Shanghai).
    Returns (allowed, used_today). Only accepted chat counts."""
    today = _today()
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    daily = user.get("daily_private", {})
    if daily.get("date") != today:
        daily = {"date": today, "count": 0}
    if daily["count"] >= PRIVATE_DAILY_LIMIT:
        si = _signin(user)
        if si.get("balance", 0) > 0:
            si["balance"] -= 1
            user["daily_private"] = daily
            _save(path, rate)
            return True, daily["count"]
        user["daily_private"] = daily
        _save(path, rate)
        return False, daily["count"]
    daily["count"] += 1
    user["daily_private"] = daily
    _save(path, rate)
    return True, daily["count"]


def media_notice(sender_id, chat_id, message_id):
    """Text-only policy : non-owner media is never
    downloaded or viewed, to save tokens. Script reply, throttled."""
    path = os.path.join(STATE, "rate.json")
    rate = _load(path, {})
    user = rate.setdefault(str(sender_id), {})
    now = time.time()
    if now - user.get("media_notice", 0) < 60:
        return
    user["media_notice"] = now
    _save(path, rate)
    try:
        api("sendMessage", {
            "chat_id": chat_id,
            "text": "我只能文字聊天，看不了图片哦 😞 "
                    "token 太费了，省着点用。用文字跟我说吧。",
            "reply_parameters": {"message_id": message_id}})
    except RuntimeError:
        pass


def strip_media(m):
    if m.get("media_kind"):
        kind = m["media_kind"]
        m["file_id"] = None
        note = "[图片未查看]" if kind in ("photo", "sticker") \
            else "[文件已隔离，未打开]"
        m["text"] = (m["text"] + " " + note).strip()
    return m


INACTIVE_DAYS = 14


def cleanup_inactive(cfg):
    """Strangers inactive 14+ days: delete their records/context data,
    keep only sign-in quota balance. Owner and trusted are exempt.
    Runs script-only inside poll, once a day."""
    now = time.time()
    cutoff = now - INACTIVE_DAYS * 86400
    users_path = os.path.join(STATE, "users.json")
    users = _load(users_path, {})
    rate_path = os.path.join(STATE, "rate.json")
    rate = _load(rate_path, {})
    expired = []
    for uid, info in list(users.items()):
        if uid == str(cfg.get("owner_id")) or uid in cfg.get("trusted_users", {}):
            continue
        if info.get("last_seen", now) < cutoff:
            expired.append(uid)
            del users[uid]
    for uid in expired:
        entry = rate.get(uid, {})
        balance = entry.get("signin", {}).get("balance", 0) \
            if isinstance(entry, dict) else 0
        kept = {"session_expired_at": int(now)}
        if balance:
            kept["signin"] = {"balance": balance}
        rate[uid] = kept
    if expired:
        for fname in ("pending-group.json", "processing-group.json"):
            qpath = os.path.join(STATE, fname)
            queue = _load(qpath, {"msgs": []})
            before = len(queue.get("msgs", []))
            queue["msgs"] = [m for m in queue.get("msgs", [])
                             if str(m.get("from_id")) not in expired]
            if len(queue["msgs"]) != before:
                _save(qpath, queue)
        _save(users_path, users)
        _save(rate_path, rate)
    return expired


def poll():
    cfg = config()
    state = _load(os.path.join(STATE, "state.json"), {})
    offset = state.get("offset", 0)
    hold = int(os.environ.get("TG_POLL_TIMEOUT", "10"))
    try:
        updates = api("getUpdates", {
            "offset": offset, "timeout": hold,
            "allowed_updates": ["message", "my_chat_member",
                                "callback_query"]},
            timeout=hold + 15)
    except RuntimeError as e:
        print(str(e) if str(e) == "NO_TOKEN" else f"POLL_ERROR:{e}")
        return 0
    if not cfg.get("bot_username"):
        try:
            me = api("getMe")
            cfg["bot_username"] = me.get("username")
            cfg["bot_id"] = me.get("id")
            save_config(cfg)
        except RuntimeError:
            pass
    if state.get("last_cleanup") != _today():
        state["last_cleanup"] = _today()
        _save(os.path.join(STATE, "state.json"), state)
        try:
            cleanup_inactive(cfg)
        except Exception:
            pass
    queued, max_id = [], offset
    session_resets = set()
    for upd in updates or []:
        max_id = max(max_id, upd.get("update_id", 0) + 1)
        member = upd.get("my_chat_member")
        if member:
            chat = member.get("chat", {})
            actor = (member.get("from") or {}).get("id")
            status = (member.get("new_chat_member") or {}).get("status")
            if status in ("member", "administrator"):
                if cfg.get("owner_id") and actor != cfg["owner_id"]:
                    # Stranger pulled the bot into a group: leave at once.
                    try:
                        api("leaveChat", {"chat_id": chat.get("id")})
                    except RuntimeError:
                        pass
                elif actor == cfg.get("owner_id"):
                    groups = cfg.setdefault("groups", {})
                    groups[str(chat.get("id"))] = chat.get("title")
                    save_config(cfg)
            continue
        if upd.get("callback_query"):
            handle_callback(cfg, upd["callback_query"])
            continue
        msg = upd.get("message")
        if not msg or (msg.get("from") or {}).get("is_bot"):
            continue
        prev_seen = record_sender(msg)
        sender_tmp = (msg.get("from") or {}).get("id")
        if sender_tmp and sender_tmp != cfg.get("owner_id") and \
                not is_trusted(cfg, sender_tmp):
            rate_tmp = _load(os.path.join(STATE, "rate.json"), {})
            marker = rate_tmp.get(str(sender_tmp), {}).get(
                "session_expired_at") if isinstance(
                    rate_tmp.get(str(sender_tmp)), dict) else None
            if marker or (prev_seen and
                          time.time() - prev_seen > INACTIVE_DAYS * 86400):
                session_resets.add(sender_tmp)
                if marker:
                    rate_tmp[str(sender_tmp)].pop("session_expired_at", None)
                    _save(os.path.join(STATE, "rate.json"), rate_tmp)
        chat_type = (msg.get("chat") or {}).get("type")
        sender_id = (msg.get("from") or {}).get("id")
        text = msg.get("text") or msg.get("caption") or ""
        if chat_type == "private":
            if not cfg.get("owner_id"):
                try_bind(cfg, msg, text)
                continue
            if sender_id != cfg["owner_id"] and is_trusted(cfg, sender_id):
                tcmd = text.strip().split()[0].split("@")[0].lower() \
                    if text.strip() else ""
                if tcmd == "/qd" or text.strip() == "签到":
                    api("sendMessage", {"chat_id": msg["chat"]["id"],
                                        "text": signin_text(cfg, sender_id)})
                    continue
                if tcmd == "/ed":
                    api("sendMessage", {"chat_id": msg["chat"]["id"],
                                        "text": my_quota_text(cfg, sender_id)})
                    continue
                if is_blocked(sender_id):
                    continue
                if tcmd in ("/help", "/ping"):
                    api("sendMessage", {
                        "chat_id": msg["chat"]["id"],
                        "text": "pong 🏓" if tcmd == "/ping" else
                                "直接说话就行，我只负责聊天，"
                                "不执行命令哦 ✨"})
                    continue
                if is_command_like(text):
                    refuse_command(
                        sender_id, msg["chat"]["id"], msg["message_id"],
                        sender_name=(msg.get("from") or {}).get("first_name"),
                        sender_username=(msg.get("from") or {}).get("username"),
                        chat_title="私聊", trigger_text=text)
                    continue
                if media_of(msg)[0] and not text.strip():
                    media_notice(sender_id, msg["chat"]["id"],
                                 msg["message_id"])
                    continue
                record_daily(sender_id, "private")
                m = strip_media(normalize(upd, msg))
                m["is_owner"] = False
                m["trusted"] = True
                queued.append(m)
                continue
            if sender_id != cfg["owner_id"]:
                # Stranger private chat : open,
                # 50 accepted messages/day each, isolated, chat-only.
                scmd = text.strip().split()[0].split("@")[0].lower() \
                    if text.strip() else ""
                if scmd == "/qd" or text.strip() == "签到":
                    if is_blocked(sender_id):
                        api("sendMessage", {
                            "chat_id": msg["chat"]["id"],
                            "text": "🚫 禁言中，解禁后才能签到。"})
                    else:
                        api("sendMessage", {
                            "chat_id": msg["chat"]["id"],
                            "text": signin_text(cfg, sender_id)})
                    continue
                if scmd == "/ed":
                    api("sendMessage", {"chat_id": msg["chat"]["id"],
                                        "text": my_quota_text(cfg, sender_id)})
                    continue
                if is_blocked(sender_id):
                    continue
                if scmd in ("/start", "/help", "/ping"):
                    api("sendMessage", {
                        "chat_id": msg["chat"]["id"],
                        "text": "pong 🏓" if scmd == "/ping" else
                                f"你好，我是{OWNER_NAME}的 Muse ✨ "
                                "直接说话就能聊天，每天最多 50 条；"
                                "我只负责聊天，不执行命令哦。"})
                    continue
                if scmd == "/token":
                    api("sendMessage", {"chat_id": msg["chat"]["id"],
                                        "text": "用量只有主人能查 📊"})
                    continue
                if is_command_like(text):
                    refuse_command(
                        sender_id, msg["chat"]["id"], msg["message_id"],
                        sender_name=(msg.get("from") or {}).get("first_name"),
                        sender_username=(msg.get("from") or {}).get("username"),
                        chat_title="私聊", trigger_text=text)
                    continue
                if media_of(msg)[0] and not text.strip():
                    media_notice(sender_id, msg["chat"]["id"],
                                 msg["message_id"])
                    continue
                allowed, _used = daily_private_check(sender_id)
                if not allowed:
                    path = os.path.join(STATE, "rate.json")
                    rate = _load(path, {})
                    user = rate.setdefault(str(sender_id), {})
                    now = time.time()
                    if now - user.get("private_notice", 0) >= 60:
                        user["private_notice"] = now
                        _save(path, rate)
                        api("sendMessage", {
                            "chat_id": msg["chat"]["id"],
                            "text": "今天的私聊额度已用完（每天 50 条，"
                                    "签到余额也已扣完），"
                                    "发 /qd 签到领额度，"
                                    "或明天再来聊吧 🌙 "
                                    "也可以在群聊 @机器人 进行对话。"})
                    continue
                m = strip_media(normalize(upd, msg))
                m["is_owner"] = False
                m["trusted"] = False
                queued.append(m)
                continue
            cmd = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
            if cmd == "/gb":
                handle_gb(cfg, msg, text)
                continue
            if cmd == "/mb":
                handle_mb(cfg, msg, text)
                continue
            if cmd in ("/start", "/manage", "/admin"):
                send_manage(cfg)
                continue
            if cmd == "/help":
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": HELP})
                continue
            if cmd == "/token":
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": usage_text()})
                continue
            if cmd == "/qd" or text.strip() == "签到":
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": signin_text(cfg, sender_id)})
                continue
            if cmd == "/ed":
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": my_quota_text(cfg, sender_id)})
                continue
            if cmd == "/ping":
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": "pong 🏓 桥是通的"})
                continue
            m = normalize(upd, msg)
            m["is_owner"] = True
            queued.append(m)
        elif chat_type in ("group", "supergroup"):
            if not mentions_bot(msg, cfg.get("bot_username")):
                continue
            is_owner = sender_id == cfg.get("owner_id")
            gcmd0 = text.strip().split()[0].split("@")[0].lower() \
                if text.strip() else ""
            if (gcmd0 == "/qd" or text.strip() in
                    ("签到", f"@{cfg.get('bot_username')} 签到")) and \
                    (is_owner or str(msg["chat"]["id"])
                     in cfg.get("groups", {})):
                note = ("🚫 禁言中，解禁后才能签到。"
                        if not is_owner and is_blocked(sender_id)
                        else signin_text(cfg, sender_id))
                api("sendMessage", {
                    "chat_id": msg["chat"]["id"], "text": note,
                    "reply_parameters": {"message_id": msg["message_id"]}})
                continue
            if gcmd0 == "/ed" and (is_owner or str(msg["chat"]["id"])
                                   in cfg.get("groups", {})):
                api("sendMessage", {
                    "chat_id": msg["chat"]["id"],
                    "text": my_quota_text(cfg, sender_id),
                    "reply_parameters": {"message_id": msg["message_id"]}})
                continue
            if not is_owner and is_blocked(sender_id):
                continue
            if not is_owner and str(msg["chat"]["id"]) not in \
                    cfg.get("groups", {}):
                continue  # group the owner never approved: ignore
            gcmd = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
            if is_owner and gcmd in ("/mb", "/start", "/manage", "/admin"):
                if gcmd == "/mb":
                    handle_mb(cfg, msg, text)
                else:
                    send_manage(cfg)
                try:
                    api("deleteMessage",
                        {"chat_id": msg["chat"]["id"],
                         "message_id": msg["message_id"]}, timeout=10)
                except RuntimeError:
                    pass
                continue
            if is_owner and gcmd == "/gb":
                handle_gb(cfg, msg, text)
                try:
                    api("deleteMessage",
                        {"chat_id": msg["chat"]["id"],
                         "message_id": msg["message_id"]}, timeout=10)
                except RuntimeError:
                    pass  # needs admin rights; broadcast already done
                continue
            if not is_owner and gcmd not in ("/token", "/help", "/ping") \
                    and is_command_like(text):
                # Hard rule : script replies exactly
                # "不执行命令", Muse never wakes, zero tokens.
                refuse_command(
                    sender_id, msg["chat"]["id"], msg["message_id"],
                    sender_name=(msg.get("from") or {}).get("first_name"),
                    sender_username=(msg.get("from") or {}).get("username"),
                    chat_title=msg["chat"].get("title"),
                    trigger_text=text)
                continue
            if not is_owner and media_of(msg)[0] and not text.strip():
                media_notice(sender_id, msg["chat"]["id"],
                             msg["message_id"])
                continue
            if not is_owner and not is_trusted(cfg, sender_id):
                allowed, wait, _, _ = rate_check(sender_id)
                if not allowed:
                    rate_notice(sender_id, msg["chat"]["id"],
                                msg["message_id"], wait)
                    continue
            if not is_owner and gcmd in ("/help", "/ping"):
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": "pong 🏓" if gcmd == "/ping"
                                    else "在群里 @我 就能聊天，我只负责"
                                         "聊天，不执行命令哦 ✨",
                                    "reply_parameters":
                                        {"message_id": msg["message_id"]}})
                continue
            if gcmd == "/token" and not is_owner:
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": "用量只有主人能查 📊",
                                    "reply_parameters":
                                        {"message_id": msg["message_id"]}})
                continue
            if gcmd == "/token" and cfg.get("owner_chat_id"):
                api("sendMessage", {"chat_id": cfg["owner_chat_id"],
                                    "text": usage_text()})
                api("sendMessage", {"chat_id": msg["chat"]["id"],
                                    "text": "用量已私聊发你 📊",
                                    "reply_parameters":
                                        {"message_id": msg["message_id"]}})
                continue
            groups = cfg.setdefault("groups", {})
            cid = str(msg["chat"]["id"])
            if groups.get(cid) != msg["chat"].get("title"):
                groups[cid] = msg["chat"].get("title")
                save_config(cfg)
            if not is_owner:
                record_daily(sender_id, "group")
            m = normalize(upd, msg)
            m["is_owner"] = is_owner
            m["trusted"] = is_trusted(cfg, sender_id)
            if not is_owner:
                strip_media(m)
            queued.append(m)
    # Advance the cursor only after the batch is safely queued.
    if queued:
        # Isolation: owner and stranger messages go to separate queues,
        # delivered to separate side chats. Stranger text never enters
        # the owner's context.
        for m in queued:
            if m.get("from_id") in session_resets:
                m["session_reset"] = True
        queue_msgs([m for m in queued if m.get("is_owner")], PENDING)
        queue_msgs([m for m in queued if not m.get("is_owner")],
                   PENDING_GROUP)
        for m in queued:
            try:
                api("sendChatAction", {"chat_id": m["chat_id"],
                                       "action": "typing"}, timeout=10)
            except RuntimeError:
                pass
    if max_id != offset:
        state["offset"] = max_id
        _save(os.path.join(STATE, "state.json"), state)
    print(f"QUEUED:{len(queued)}")
    return len(queued)


def fetch_media():
    changed = 0
    for path, sub in ((PENDING, "media"), (PENDING_GROUP, "media-group")):
        cur = _load(path, {"msgs": []})
        dirty = 0
        for m in cur.get("msgs", []):
            if m.get("file_id") and not m.get("media_path"):
                try:
                    dest = download_file(
                        m["file_id"],
                        os.path.join(DATA, sub, str(m["update_id"])))
                    m["media_path"] = dest
                    dirty += 1
                except Exception as e:
                    m["media_error"] = str(e)[:120]
        if dirty:
            _save(path, cur)
            changed += dirty
    print(f"FETCHED:{changed}")


def send(chat_id, text, reply_to=None, key=None):
    ledger_path = os.path.join(DATA, "sent_keys.json")
    ledger = _load(ledger_path, {})
    if key and key in ledger:
        print("SEND_ALREADY_SENT")
        return
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
    for i, chunk in enumerate(chunks):
        params = {"chat_id": chat_id, "text": chunk}
        if reply_to and i == 0:
            params["reply_parameters"] = {"message_id": reply_to}
        api("sendMessage", params)
    if key:
        ledger[key] = int(time.time())
        if len(ledger) > 500:
            ledger = dict(sorted(ledger.items(),
                                 key=lambda kv: kv[1])[-500:])
        _save(ledger_path, ledger)
    print("SENT")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("poll")
    sub.add_parser("fetch-media")
    sub.add_parser("health")
    sub.add_parser("setup-profile")
    sub.add_parser("bind-open")
    sub.add_parser("usage")
    sub.add_parser("blocked")
    p = sub.add_parser("unblock")
    p.add_argument("user_id")
    p = sub.add_parser("block")
    p.add_argument("user_id", type=int)
    p.add_argument("minutes", type=float)
    p.add_argument("--reason", default="主人手动禁言")
    p = sub.add_parser("send")
    p.add_argument("chat_id", type=int)
    p.add_argument("--reply-to", type=int)
    p.add_argument("--key")
    sub.add_parser("broadcast")
    sub.add_parser("cleanup")
    p = sub.add_parser("proactive")
    p.add_argument("--key")
    p = sub.add_parser("send-file")
    p.add_argument("chat_id", type=int)
    p.add_argument("path")
    p.add_argument("--caption", default="")
    p.add_argument("--as-photo", action="store_true")
    args = ap.parse_args()

    if args.cmd == "poll":
        poll()
    elif args.cmd == "fetch-media":
        fetch_media()
    elif args.cmd == "blocked":
        rate = _load(os.path.join(STATE, "rate.json"), {})
        now = time.time()
        print(json.dumps(
            {u: int(v["blocked_until"] - now) for u, v in rate.items()
             if isinstance(v, dict)
             and v.get("blocked_until", 0) > now}, ensure_ascii=False))
    elif args.cmd == "unblock":
        path = os.path.join(STATE, "rate.json")
        rate = _load(path, {})
        if args.user_id in rate:
            rate[args.user_id].pop("blocked_until", None)
            rate[args.user_id]["strikes"] = []
            _save(path, rate)
        print("UNBLOCKED")
    elif args.cmd == "block":
        cfg = config()
        path = os.path.join(STATE, "rate.json")
        rate = _load(path, {})
        user = rate.setdefault(str(args.user_id), {})
        user["blocked_until"] = time.time() + args.minutes * 60
        _save(path, rate)
        name = username = None
        chat_id = chat_title = None
        for cid, title in cfg.get("groups", {}).items():
            try:
                member = api("getChatMember",
                             {"chat_id": int(cid),
                              "user_id": args.user_id}, timeout=15)
                info = member.get("user", {})
                name, username = info.get("first_name"), info.get("username")
                chat_id, chat_title = int(cid), title
                break
            except RuntimeError:
                continue
        mins = f"{args.minutes:g}分钟"
        alert = build_block_alert(
            args.user_id, name, username, chat_id, chat_title,
            user.get("strike_texts", []), user["blocked_until"],
            heading=f"🚫 Telegram 群友已被禁言{mins}",
            reason=args.reason + ("，此前触发消息：" if
                                  user.get("strike_texts") else ""))
        if not os.environ.get("TG_NO_NOTIFY"):
            try:
                rc = notify_owner(alert)
                print("ALERT_NOTIFY:", rc)
            except Exception as e:
                print("ALERT_NOTIFY: failed", e)
        print(alert)
        print("BLOCKED")
    elif args.cmd == "usage":
        print(usage_text())
    elif args.cmd == "bind-open":
        code = secrets.token_urlsafe(9)
        _save(os.path.join(DATA, "bind.json"),
              {"code": code, "expires": int(time.time()) + 600})
        print(f"BIND_CODE:{code}")
    elif args.cmd == "health":
        cfg = config()
        try:
            me = api("getMe", timeout=15)
            bot = f"@{me.get('username')}"
        except RuntimeError as e:
            bot = f"ERROR:{e}"
        pending = len(_load(PENDING, {"msgs": []}).get("msgs", []))
        pending_group = len(
            _load(PENDING_GROUP, {"msgs": []}).get("msgs", []))
        print(json.dumps({
            "bot": bot, "owner_bound": bool(cfg.get("owner_id")),
            "groups": cfg.get("groups", {}), "pending": pending,
            "pending_group": pending_group,
        }, ensure_ascii=False))
    elif args.cmd == "setup-profile":
        commands = [
            {"command": "start", "description": "开始 / 说明"},
            {"command": "help", "description": "使用说明"},
            {"command": "ed", "description": "查看我的额度"},
            {"command": "qd", "description": "签到领聊天额度"},
            {"command": "ping", "description": "测活"}]
        api("setMyCommands", {"commands": commands})
        cfg = config()
        if cfg.get("owner_chat_id"):
            # /gb exists only in the owner's private chat menu:
            # invisible to everyone else.
            owner_commands = [dict(c) for c in commands]
            owner_commands[0]["description"] = "管理菜单"
            owner_commands.insert(2, {"command": "token",
                "description": "查看 Token 用量统计"})
            api("setMyCommands", {
                "commands": owner_commands + [
                    {"command": "gb",
                     "description": "全局广播到所有群（仅主人）"},
                    {"command": "mb",
                     "description": "添加信任用户 /mb @用户名（仅主人）"}],
                "scope": {"type": "chat",
                          "chat_id": cfg["owner_chat_id"]}})
        api("setMyDescription", {"description":
            f"{OWNER_NAME}的个人 AI 伙伴 Muse。私聊可聊天；群里 @我 才会回应。"})
        api("setMyShortDescription", {"short_description":
            f"{OWNER_NAME}的 Muse ✨ 私聊直达，群里 @我"})
        print("PROFILE_OK")
    elif args.cmd == "send":
        send(args.chat_id, sys.stdin.read().strip(),
             args.reply_to, args.key)
    elif args.cmd == "broadcast":
        text = sys.stdin.read().strip()
        cfg = config()
        if not cfg.get("groups"):
            print("NO_GROUPS")
            return 1
        ok, fail = broadcast_text(cfg, text)
        for title in ok:
            print(f"BROADCAST_OK:{title}")
        for title in fail:
            print(f"BROADCAST_FAIL:{title}")
    elif args.cmd == "cleanup":
        expired = cleanup_inactive(config())
        print(f"CLEANED:{len(expired)}")
    elif args.cmd == "proactive":
        cfg = config()
        if not cfg.get("owner_chat_id"):
            print("NO_OWNER")
            return 1
        send(cfg["owner_chat_id"], sys.stdin.read().strip(), key=args.key)
    elif args.cmd == "send-file":
        method = "sendPhoto" if args.as_photo else "sendDocument"
        field = "photo" if args.as_photo else "document"
        api(method, {"chat_id": args.chat_id, "caption": args.caption},
            files={field: args.path}, timeout=120)
        print("SENT_FILE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
