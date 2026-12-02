"""配置扁平化：schema 用 object 分组呈现，运行期统一按叶子 key 读取。

`_conf_schema.json` 为了让 WebUI 里出现清晰的分组（基础 / 输出 / 数据 / 高级），
用 `type: object` 做了两级嵌套；业务代码没有必要跟着逐层走
`config["数据"]["后端服务"]["backend_port"]`，所以在插件初始化时拍平一次，
之后一律 `self.config.get("backend_port", 默认值)`。

拍平规则：

- 只递归 `dict`（也就是 schema 里的 object 分组），列表、标量、模板列表条目
  都按叶子值原样保留；
- 分组不存在（用户旧配置、或某组整组缺省）时不报错，只是那个 key 不出现，
  由调用方的 `.get(key, 默认值)` 兜底；
- 不做字符串/数值转换，值的类型完全由 schema 决定。
"""

from collections.abc import Mapping
from typing import Any


def flatten_config(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """把分组配置拍平成「叶子 key → 值」的普通 dict。"""

    flat: dict[str, Any] = {}
    _flatten_into(raw, flat)
    return flat


def _flatten_into(node: Any, flat: dict[str, Any]) -> None:
    if not isinstance(node, Mapping):
        return
    for key, value in node.items():
        if isinstance(value, Mapping):
            _flatten_into(value, flat)
        else:
            flat[str(key)] = value
