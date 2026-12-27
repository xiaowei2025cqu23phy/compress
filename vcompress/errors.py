"""调用方可区分的运行时错误。参数错误沿用 ValueError。"""


class VCompressError(RuntimeError):
    """外部环境或媒体文件导致的错误。"""


class ToolError(VCompressError):
    """没有找到能正常运行的 FFmpeg 工具。"""


class ProbeError(VCompressError):
    """无法读取视频流或媒体信息。"""


class EncodeError(VCompressError):
    """编码或发布输出失败。"""


class Cancelled(VCompressError):
    """用户主动取消了操作。"""
