"""A stand-in for the Infisical API, so the resolver's behaviour can be pinned without a project.

The real `infisical` CLI talks to it: only the server is faked, never the tool the plugin runs,
so what these tests exercise is the resolver against the CLI it actually invokes.

Driven by the environment:
  FAKE_PORT   the port to listen on (127.0.0.1 only)
  FAKE_MODE   found | empty | imports | unauth | noenv
  FAKE_VALUE  the secret's value in the modes that hold one
  FAKE_NAME   the secret's name

Every request line is echoed to stderr, which is what lets a test assert on the query the CLI
built rather than only on what came back.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

MODE = os.environ.get("FAKE_MODE", "found")
VALUE = os.environ.get("FAKE_VALUE", "s3cr3t-value")
NAME = os.environ.get("FAKE_NAME", "API_KEY")
PORT = int(os.environ.get("FAKE_PORT", "8099"))


def secret(env, name, value):
    return {
        "id": "1", "_id": "1", "workspace": "w", "environment": env, "version": 1,
        "type": "shared", "secretKey": name, "secretValue": value, "secretComment": "",
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        print("REQ %s" % self.path, file=sys.stderr, flush=True)
        if MODE == "unauth":
            self.send_response(401)
            body = json.dumps({"message": "Unauthorized", "error": "UnauthorizedError"})
        elif MODE == "noenv":
            self.send_response(404)
            body = json.dumps(
                {"message": "Environment with slug 'nope' not found", "error": "NotFound"}
            )
        elif MODE == "empty":
            self.send_response(200)
            body = json.dumps({"secrets": [], "imports": []})
        elif MODE == "imports":
            # Nothing in the requested env or folder: the only secret of that name is reachable
            # through an import of another environment, which is the case `imports=false` drops.
            self.send_response(200)
            body = json.dumps({
                "secrets": [],
                "imports": [{
                    "secretPath": "/shared/other-folder", "environment": "dev", "folderId": "f1",
                    "secrets": [secret("dev", NAME, VALUE)],
                }],
            })
        else:
            self.send_response(200)
            body = json.dumps({"secrets": [secret("prod", NAME, VALUE)], "imports": []})
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    do_POST = do_GET


HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
