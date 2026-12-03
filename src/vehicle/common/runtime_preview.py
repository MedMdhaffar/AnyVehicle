"""Optional latest-only preview. No optional file I/O on the frame thread."""
import threading
import time


class PreviewWriter:
    def __init__(self, directory, metrics, interval=.5):
        self.directory, self.metrics, self.interval = directory, metrics, interval
        self.condition = threading.Condition()
        self.pending = None
        self.next_offer = 0
        self.stopping = False
        self.revision = self.errors = self.coalesced = 0
        self.thread = threading.Thread(target=self._run, name='preview-writer', daemon=True)
        self.thread.start()

    def offer(self, pixels, boxes):
        now = time.monotonic()
        if now < self.next_offer: return
        self.next_offer = now + self.interval
        with self.condition:
            self.coalesced += int(self.pending is not None)
            self.pending = (pixels.copy(), [tuple(box['bbox']) for box in boxes])
            self.condition.notify()

    def _run(self):
        import cv2
        while True:
            with self.condition:
                self.condition.wait_for(lambda:self.pending is not None or self.stopping)
                if self.pending is None: return
                pixels, boxes = self.pending
                self.pending = None
            try:
                with self.metrics.span('preview.prepare'):
                    for x1,y1,x2,y2 in boxes:
                        cv2.rectangle(pixels,(x1,y1),(x2,y2),(145,230,180),2)
                with self.metrics.span('preview.jpeg_encode'):
                    ok, encoded = cv2.imencode('.jpg',pixels)
                if not ok: raise RuntimeError('preview_encoding')
                with self.metrics.span('preview.write'):
                    temporary = self.directory/'preview.tmp'
                    temporary.write_bytes(encoded.tobytes());temporary.chmod(0o600)
                    temporary.replace(self.directory/'preview.jpg')
                self.revision += 1
            except Exception:
                self.errors += 1

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        self.thread.join()  # At most one in-flight and one latest preview.
