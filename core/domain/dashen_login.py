"""大神登录的领域模型：扫码会话状态、role_id 识别与凭据拼装（纯逻辑，无 IO）。

为什么单独一层：扫码轮询、浏览器扫码两条路最终都归约到同一组数据
（`role_id` + `token`），把「状态怎么变」「返回的 JSON 里哪些算 role_id」
放在这里，上面两层（service / 指令）就只剩编排，不必各自再写一遍判断。

一条硬约束来自上游：token 与 roleId 必须同属一个大神账号，拿 A 的 token 查 B 的
role_id 会被直接拒。所以这里不做任何「猜一个凑合用」的兜底——识别不出来就
返回空，让用户重新扫码。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

# 大神网页端登录的 product 标识，二维码与轮询都靠它区分站点。
QR_PRODUCT = "godlike_web"
# 二维码有效期：网易侧约 3 分钟，这里略短一点，避免用户扫到一半失效。
QR_TTL_SECONDS = 170.0



class QrState(str, Enum):
    """扫码会话状态。取值直接用于对用户的提示分支。"""

    WAITING = "waiting"        # 已出码，还没人扫
    SCANNED = "scanned"        # 手机已扫，等用户在大神 App 里点确认
    CONFIRMED = "confirmed"    # 手机已确认，登录态成立
    EXPIRED = "expired"        # 二维码失效 / 超时 / 被取消
    FAILED = "failed"          # 轮询出错等异常


# 网易统一登录二维码状态码。408 = 未扫；409 / 400 = 已扫待确认；200 = 确认完成。
# 409 是站点自己前端 bundle 里的判定值（`qrcodeauthstatus` 返回非 408 即进入确认轮询，
# `qrcodeauth` 以 409 表示「还在等手机点确认」）；400 是实测另一处的「已扫」码值，
# 两者都当已扫处理，避免不同入口返回不一样时状态卡在 waiting。
_QR_CODE_TO_STATE = {
    "408": QrState.WAITING,
    "400": QrState.SCANNED,
    "409": QrState.SCANNED,
    "200": QrState.CONFIRMED,
}
# 二维码已作废（过期/被新码顶掉）。
_QR_DEAD_CODES = frozenset({"403", "404", "410"})


def state_from_code(ret_code: str) -> QrState | None:
    """把网易返回的 retCode 映射成会话状态；未知码返回 None（调用方继续轮询）。"""
    code = str(ret_code or "").strip()
    if code in _QR_CODE_TO_STATE:
        return _QR_CODE_TO_STATE[code]
    if code in _QR_DEAD_CODES:
        return QrState.EXPIRED
    return None


@dataclass
class QrSession:
    """一次扫码登录会话。

    `uuid` 由 `getqrcodeid` 下发，轮询与取图都靠它；`qr_bytes` 是二维码图片原始字节，
    指令层直接当图片发出去（不落盘，扫完即弃）。
    """

    user_key: str
    uuid: str = ""
    qr_bytes: bytes = b""
    state: QrState = QrState.WAITING
    message: str = "请用大神 App 扫码"
    created_at: float = field(default_factory=time.time)
    # 浏览器里识别到的账号标识（充值中心角色列表里第一个合法 role_id）
    role_id: int = 0
    # 浏览器里换到的 token；识别不到 role_id 或上游拒绝时为空
    token: str = ""
    # 已推送过的最高阶段，避免同一状态反复打扰用户（waiting < scanned < confirmed）
    _pushed_stage: int = 0
    # 上一次看到的「已扫」原始码值，用于去抖（连续两次一致才认）
    _pending_code: str = ""

    @property
    def expired(self) -> bool:
        return time.time() - self.created_at > QR_TTL_SECONDS

    @property
    def finished(self) -> bool:
        return self.state in (QrState.CONFIRMED, QrState.EXPIRED, QrState.FAILED)

    def stage(self) -> int:
        """当前状态的推进档位：数值变大才值得再推一条消息。"""
        return {
            QrState.WAITING: 0,
            QrState.SCANNED: 1,
            QrState.CONFIRMED: 2,
        }.get(self.state, 3)

    def should_push(self) -> bool:
        """状态推进到新档位时返回 True，并把档位记下（同一档只推一次）。"""
        stage = self.stage()
        if stage <= self._pushed_stage:
            return False
        self._pushed_stage = stage
        return True


def mask_token(token: str, keep: int = 4) -> str:
    """把 token 遮成 `abcd…wxyz`，用于日志与聊天回显（凭据不进聊天）。"""
    text = str(token or "")
    if len(text) <= keep * 2:
        return "*" * len(text)
    return f"{text[:keep]}…{text[-keep:]}"
