"""Discord webhook notices for the shared worker. Never interrupts measurement."""
import json
import sys
import time
import urllib.request

import yaml
from summary import number

LIMIT = 2000  # Discord message content limit
MENTION = "@everyone\n"


COLORS = {"start": 0x3498DB, "done": 0x2ECC71, "partial": 0xF1C40F, "failed": 0xE74C3C}
FIELD_LIMIT = 1024  # Discord embed field value limit


def send(settings, content, everyone=False, embed=None):
    """embed가 있으면 content 대신 embed를 보낸다."""
    url = settings.get("discord_webhook_url")
    if not url:
        return False
    # 시작, 종료만 팀 전원을 부르고 그 밖의 멘션은 막는다.
    # 본문의 @everyone, @here는 끊어서 접두 멘션만 울리게 한다.
    content = content.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    prefix = MENTION if everyone else ""
    payload = {"content": (prefix + ("" if embed else content))[:LIMIT],
               "allowed_mentions": {"parse": ["everyone"] if everyone else []}}
    if embed:
        payload["embeds"] = [embed]
    body = json.dumps(payload).encode("utf-8")
    # Discord rejects urllib's default User-Agent.
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "pp8-worker"})
    try:
        with urllib.request.urlopen(request, timeout=5):
            return True
    except Exception as exc:
        # 예외 문구에 웹훅 토큰이 섞일 수 있어 종류와 상태 코드만 남긴다.
        print(f"알림 전송 실패: {type(exc).__name__} {getattr(exc, 'code', '')}".rstrip(), file=sys.stderr, flush=True)
        return False


def as_text(value):
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def known(value):
    return "?" if value is None else value


def footer(meta):
    meta = meta or {}
    commit = str(known(meta.get("pipeline_commit")))[:7]
    return {"text": f"commit {commit} | dirty {known(meta.get('pipeline_dirty'))} | governor {known(meta.get('cpu_governor'))}"}


def embed(title, state, fields, meta):
    return {"title": title[:256], "color": COLORS[state],
            "fields": [{"name": k, "value": str(v)[:FIELD_LIMIT] or "-", "inline": inline} for k, v, inline in fields],
            "footer": footer(meta)}


def cv_text(row):
    try:
        avg, sd = float(row["avg_ts"]), float(row["stddev_ts"])
        return f"{sd / avg * 100:.2f}%" if avg else "미기록"
    except (KeyError, TypeError, ValueError):
        return "미기록"


def summarize_rows(rows):
    lines = []
    for r in rows:
        mode = f" {r['load_mode']}" if r.get("load_mode") else ""
        cpus = f" cpus={r['cpus']}" if r.get("cpus") else ""
        lines.append(f"{r.get('test')} t{r.get('threads')}{mode}{cpus}: {number(r.get('avg_ts'), ' tok/s')} (CV {cv_text(r)})")
    text, shown = "", 0
    for line in lines:
        if len(text) + len(line) + 20 > FIELD_LIMIT:
            break
        text += line + "\n"; shown += 1
    if shown < len(lines):
        text += f"외 {len(lines) - shown}개"
    return text.strip()


def send_embed(settings, title, state, fields, meta, everyone):
    """글자 요약은 같은 필드에서 만든다. 임베드를 못 만들면 글자로라도 보낸다."""
    text = f"{title}: {fields[0][1]}\n" + "\n".join(f"{k}: {v}" for k, v, _ in fields[1:])
    try:
        card = embed(title, state, fields, meta)
    except Exception as exc:
        print(f"임베드 생성 실패: {type(exc).__name__}", file=sys.stderr, flush=True)
        card = None
    send(settings, text, everyone=everyone, embed=card)


def notify_start(settings, ident, submitter, req, conditions, meta=None):
    fields = [("요청", ident, False), ("제출자", submitter, True), ("모델", req.get("model"), True),
              ("스레드", as_text(req.get("threads")), True), ("입력 길이", as_text(req.get("prompt_tokens")), True),
              ("생성 길이", as_text(req.get("gen_tokens")), True), ("반복", req.get("repeat"), True),
              ("조건 수", conditions, True), ("warmup_s", req.get("warmup_s", 0), True)]
    if req.get("cpus"):
        fields.append(("CPU 집합", as_text(req['cpus']), False))
    send_embed(settings, "측정 시작", "start", fields, meta, everyone=True)


RISK_NOTICE_LIMIT = 3  # 조건이 연달아 실패해도 디스코드 속도 제한에 종료 알림이 막히지 않게 한다


def risk_notifier(settings, ident):
    sent = 0
    def notice(c):
        nonlocal sent
        sent += 1
        if sent > RISK_NOTICE_LIMIT:
            return
        mode = f" {c['load_mode']}" if c.get("load_mode") else ""
        cpus = f" cpus={c['cpus']}" if c.get("cpus") else ""
        tail = "\n이후 실패는 종료 알림에 개수로 알립니다" if sent == RISK_NOTICE_LIMIT else ""
        send(settings, f"위험 신호: {ident}\n조건 {c['order']}/{c['total']} {c['test']} 스레드 {c['threads']}{mode}{cpus}"
             f" 실패 ({c['reason']}){tail}")
    return notice


def notify_end(settings, ident, state, started=None, note=None, meta=None, everyone=True, rows=None):
    fields = [("요청", ident, False), ("결과", state, True)]
    if started is not None:
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        fields.append(("소요 시간", f"{minutes}분 {seconds}초", True))
    if meta and meta.get("failed"):
        fields.append(("실패 조건", f"{meta['failed']}개 / 성공 {meta.get('ok', 0)}개", True))
    if note:
        fields.append(("사유", note, False))
    if rows:
        fields.append(("결과 요약", summarize_rows(rows), False))
    send_embed(settings, "측정 종료", state if state in COLORS else "failed", fields, meta, everyone)


SHARED_SETTINGS = "/srv/pp8/settings.yaml"


def with_shared_webhook(settings, shared=None):
    """개인 설정에 키가 없을 때만 공용 설정의 웹훅을 쓴다. 빈 값은 알림 끄기다 (#75)."""
    if "discord_webhook_url" in settings:
        return settings
    try:
        with open(shared or SHARED_SETTINGS, encoding="utf-8") as f:
            url = (yaml.safe_load(f) or {}).get("discord_webhook_url")
    except FileNotFoundError:
        return settings
    except (OSError, yaml.YAMLError, AttributeError) as exc:
        print(f"공용 설정을 읽지 못해 알림 없이 측정합니다: {type(exc).__name__}", file=sys.stderr, flush=True)
        return settings
    return {**settings, "discord_webhook_url": url} if url else settings
