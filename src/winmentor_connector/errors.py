class ConnectorError(Exception):
    """Public errors contain static codes, never payloads, credentials or COM exceptions."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
