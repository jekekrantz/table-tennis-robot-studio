"""Serve a local drill review with byte-range seeking for source recordings."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re


class ReviewHandler(SimpleHTTPRequestHandler):
    def send_head(self):
        self.remaining = None
        diagnostic=re.fullmatch(r"/([\w-]+-analysis)/inspection/(\d{13})/(\d{1,4})/(\d{1,8})(-observed)?\.png",
                                self.path.split("?",1)[0])
        if diagnostic:
            return self.send_diagnostic(*diagnostic.groups())
        path = Path(self.translate_path(self.path))
        header = self.headers.get("Range")
        if not header or path.suffix.lower() not in {".mp4", ".wav"} or not path.is_file():
            return super().send_head()
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
        try:
            stream = path.open("rb")
        except OSError:
            self.send_error(404)
            return None
        size = stream.seek(0, 2)
        if match and any(match.groups()):
            start_text, end_text = match.groups()
            start = int(start_text) if start_text else max(0, size-int(end_text))
            end = min(size-1,int(end_text)) if start_text and end_text else size-1
        else:
            start,end = size,-1
        if not 0 <= start <= end < size:
            stream.close()
            self.send_response(416)
            self.send_header("Content-Range",f"bytes */{size}")
            self.send_header("Content-Length","0")
            self.end_headers()
            return None
        stream.seek(start)
        self.remaining = end-start+1
        self.send_response(206)
        self.send_header("Content-Type",self.guess_type(str(path)))
        self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length",str(self.remaining))
        self.end_headers()
        return stream

    def send_diagnostic(self, analysis, token, shot, frame, observed=None):
        root=Path(self.directory).resolve()
        analysis_path=(root/analysis).resolve()
        source_dir=(root/analysis.removesuffix("-analysis")).resolve()
        if analysis_path.parent!=root or source_dir.parent!=root:
            self.send_error(404)
            return None
        return self.send_diagnostic_from(source_dir, analysis_path, token, shot, frame, observed)

    def send_diagnostic_from(self, source_dir, analysis_path, token, shot, frame, observed=None):
        from io import BytesIO
        try:
            from tools.drill_detection_diagnostics import render, render_sheet
        except ImportError:
            self.send_error(503,"Start the server with the drill analysis Python environment")
            return None
        sources=[path for path in source_dir.glob(f"drill-run-{token}-capture-*")
                 if path.is_dir() and path.resolve().parent==source_dir]
        if len(sources)!=1:
            self.send_error(404,"Recording not found")
            return None
        try:
            panels=render(sources[0],analysis_path,int(shot),int(frame),observed_only=bool(observed))
            if observed:
                import cv2
                image,crop,depth,focal,outline=panels
                data=cv2.imencode(".png",image)[1].tobytes()
            else:
                data=render_sheet(panels)
        except (OSError,ValueError) as error:
            self.send_error(404,str(error))
            return None
        self.send_response(200)
        self.send_header("Content-Type","image/png")
        self.send_header("Content-Length",str(len(data)))
        if observed:
            for key,values in (("Crop",crop),("Depth",depth),("Focal",focal)):
                self.send_header("X-"+key,",".join(map(str,values)))
            import json
            self.send_header("X-Outline",json.dumps(outline,separators=(",",":")))
        else:
            import json
            self.send_header("X-Panel-Labels",json.dumps([title for title,_ in panels],ensure_ascii=True))
        self.send_header("Cache-Control","private, max-age=300")
        self.end_headers()
        return BytesIO(data)

    def copyfile(self, source, outputfile):
        if self.remaining is None:
            return super().copyfile(source,outputfile)
        remaining = self.remaining
        while remaining:
            data = source.read(min(remaining, 256 * 1024))
            if not data:
                break
            outputfile.write(data)
            remaining -= len(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--port",type=int,default=8893)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("directory must exist")
    handler=partial(ReviewHandler,directory=str(args.directory))
    with ThreadingHTTPServer(("127.0.0.1",args.port),handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
