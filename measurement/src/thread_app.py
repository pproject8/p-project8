"""로컬 브라우저 앱과 CLI. 벤치마크를 실행하지 않는다."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from thread_hardware import detect_hardware
from thread_recommend import recommend


def api_result(path, hardware):
    url = urlsplit(path)
    if url.path == "/api/hardware":
        return 200, hardware
    if url.path != "/api/recommend":
        return 404, {"error": "페이지를 찾을 수 없습니다."}
    try:
        query = parse_qs(url.query, keep_blank_values=True)
        manual = query.get("mode") == ["manual"]
        expected = {"q", "mode", "p", "e", "h"} if manual else {"q"}
        if set(query) != expected or any(len(values) != 1 for values in query.values()):
            raise ValueError("성능 비율과 코어 구성을 각각 하나씩 입력하세요.")
        if manual:
            try:
                counts = {key: int(query[key][0]) for key in ("p", "e", "h")}
            except ValueError:
                raise ValueError("P코어, E코어, 추가 HT 수는 정수로 입력하세요.") from None
        else:
            if not hardware["supported"]:
                return 422, {"error": hardware["reason"]}
            counts = {key: hardware[key] for key in ("p", "e", "h")}
        result = recommend(counts["p"], counts["e"], counts["h"], float(query["q"][0]))
        return 200, {**result, "input_source": "manual" if manual else "auto", "hardware_counts": counts}
    except ValueError as exc:
        return 400, {"error": str(exc)}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path == "/":
            status, content_type = 200, "text/html; charset=utf-8"
            content = Path(__file__).with_name("thread_app.html").read_bytes()
        else:
            status, result = api_result(self.path, detect_hardware())
            content_type = "application/json; charset=utf-8"
            content = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)


def main():
    parser = argparse.ArgumentParser(description="실제 측정 없는 근사식 기반 스레드 추천")
    parser.add_argument("--serve", action="store_true", help="127.0.0.1에서 로컬 앱 실행")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--q", type=float, default=90, help="원하는 성능 비율 (50~100)")
    args = parser.parse_args()
    if args.serve:
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            print(f"http://127.0.0.1:{server.server_port} 에서 앱을 여세요. 종료: Ctrl+C", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return
    status, result = api_result(f"/api/recommend?q={args.q}", detect_hardware())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if status != 200:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
