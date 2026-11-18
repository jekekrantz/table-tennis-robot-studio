#!/usr/bin/env python3
"""Copy a retained developer artifact from the Android WebView over CDP."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import urllib.request

import websocket


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--cdp", default="http://127.0.0.1:9222")
    parser.add_argument("--session-id", default="")
    parser.add_argument("--kind", default="log")
    args = parser.parse_args()

    targets = json.load(urllib.request.urlopen(f"{args.cdp}/json"))
    target = next(item for item in targets if item.get("type") == "page")
    expression = f"""
      (async () => {{
        const db = await new Promise((resolve, reject) => {{
          const request = indexedDB.open(DeveloperShotAnalysis.DB_NAME);
          request.onsuccess = () => resolve(request.result);
          request.onerror = () => reject(request.error);
        }});
        try {{
          const artifacts = await new Promise((resolve, reject) => {{
            const request = db.transaction('artifacts', 'readonly').objectStore('artifacts').getAll();
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
          }});
          const matches = artifacts.filter(item => item.kind === {json.dumps(args.kind)}
            && (!{json.dumps(args.session_id)} || item.sessionId === {json.dumps(args.session_id)}));
          matches.sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)));
          if (!matches.length) throw new Error('No matching retained artifact');
          const artifact = matches[0];
          return {{ id:artifact.id, sessionId:artifact.sessionId, mimeType:artifact.mimeType,
            text:await artifact.blob.text() }};
        }} finally {{ db.close(); }}
      }})()
    """
    socket = websocket.create_connection(target["webSocketDebuggerUrl"], suppress_origin=True)
    try:
        socket.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": expression, "awaitPromise": True, "returnByValue": True},
        }))
        while True:
            message = json.loads(socket.recv())
            if message.get("id") != 1:
                continue
            if "exceptionDetails" in message:
                raise RuntimeError(message["exceptionDetails"].get("text", "WebView evaluation failed"))
            value = message["result"]["result"].get("value")
            if not isinstance(value, dict) or "text" not in value:
                raise RuntimeError("WebView did not return an artifact")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(value["text"], encoding="utf-8")
            print(json.dumps({key:value[key] for key in ("id", "sessionId", "mimeType")}, indent=2))
            break
    finally:
        socket.close()


if __name__ == "__main__":
    main()
