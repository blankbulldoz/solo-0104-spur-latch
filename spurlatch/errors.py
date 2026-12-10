class RequestError(Exception):
    def __init__(self, status, code, **details):
        super().__init__(code)
        self.status = status
        self.code = code
        self.details = details


class DamagedVolume(Exception):
    """The active on-disk history cannot be established safely."""
