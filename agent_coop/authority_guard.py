"""配置错误类型。

样例准入守卫随后落在本模块。当前只提供带稳定 code 的 ConfigError。
"""


class ConfigError(ValueError):
    """带稳定 code 的配置形状错误。"""

    def __init__(self, code):
        self.code = code
        super().__init__(code)
