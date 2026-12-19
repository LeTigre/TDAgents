"""A stand-in webhook endpoint for the queue demo: logs each event, answers 500 to the first N requests.

  python scripts/webhook_receiver.py LOG [PORT] [FAIL_FIRST]
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

log = open(sys.argv[1], "w")
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8799
fail_first = int(sys.argv[3]) if len(sys.argv) > 3 else 2
calls = 0


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        global calls
        calls += 1
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        code = 500 if calls <= fail_first else 200
        log.write(f"{time.strftime('%H:%M:%S')}  {code}  event #{self.headers['X-TD-Event-Id']} "
                  f"{body['type']} job {body['job_id']}\n")
        log.flush()
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()


HTTPServer(("127.0.0.1", port), H).serve_forever()
