import fcntl


class VolumeBusy(Exception):
    pass


class VolumeLock:
    def __init__(self, root):
        self.handle = (root / 'spur.guard').open('a+b')
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.handle.close()
            raise VolumeBusy('卷已由另一进程接管') from exc
        except BaseException:
            self.handle.close()
            raise

    def close(self):
        self.handle.close()
