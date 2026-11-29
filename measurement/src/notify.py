"""Discord webhook notices for the shared worker. Never interrupts measurement."""
import json
import sys
import time
import urllib.request

import yaml

LIMIT = 2000  # Discord message content limit
MENTION = "@everyone\n"


def send(settings, content, everyone=False):
    url = settings.get("discord_webhook_url")
    if not url:
        return False
    # 시작, 종료만 팀 전원을 부르고 그 밖의 멘션은 막는다.
    # 본문의 @everyone, @here는 끊어서 접두 멘션만 울리게 한다.
    content = content.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    content = ((MENTION if everyone else "") + content)[:LIMIT]
    mentions = {"parse": ["everyone"] if everyone else []}
    body = json.dumps({"content": content, "allowed_mentions": mentions}).encode("utf-8")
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


def notify_start(settings, ident, submitter, conditions, repeat):
    send(settings, f"측정 시작: {ident}\n제출자: {submitter}\n조건: {conditions}개 × 반복 {repeat}회", everyone=True)


RISK_NOTICE_LIMIT = 3  # 조건이 연달아 실패해도 디스코드 속도 제한에 종료 알림이 막히지 않게 한다


def risk_notifier(settings, ident):
    sent = 0
    def notice(c):
        nonlocal sent
        sent += 1
        if sent > RISK_NOTICE_LIMIT:
            return
        mode = f" {c['load_mode']}" if c.get("load_mode") else ""
        tail = "\n이후 실패는 종료 알림에 개수로 알립니다" if sent == RISK_NOTICE_LIMIT else ""
        send(settings, f"위험 신호: {ident}\n조건 {c['order']}/{c['total']} {c['test']} 스레드 {c['threads']}{mode}"
             f" 실패 ({c['reason']}){tail}")
    return notice


def notify_end(settings, ident, state, started=None, note=None, meta=None, everyone=True):
    lines = [f"측정 종료: {ident}", f"결과: {state}"]
    if started is not None:
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        lines.append(f"소요 시간: {minutes}분 {seconds}초")
    if meta and meta.get("failed"):
        lines.append(f"실패 조건: {meta['failed']}개 / 성공 {meta.get('ok', 0)}개")
    if note:
        lines.append(f"사유: {note}")
    send(settings, "\n".join(lines), everyone=everyone)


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
