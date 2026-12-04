# 怎么拿 role_id 和 token（大神凭据获取）

> 本文件复制自上游 [`AddOneSecondL/Overstats`](https://github.com/AddOneSecondL/Overstats) 仓库的 `Faststart.md`（commit `311259f`，MIT 许可），
> 并按本插件的用法改写：凭据填在 AstrBot WebUI 的「基础 → 大神账号」里，不需要手改后端的 `config.py`。
> 上游更新时以原仓库为准。

本文档说明如何准备 Overstats 后端最基本的网易大神凭据。

> **先试插件自带的路**：直接发 `/ow 扫码`——
> 浏览器不用重复下载：插件会先找容器里现成的 Chromium（别的插件装好的、系统缓存
> 里的都行；版本对得上就复用，对不上也先拿来试），跑不通再发 `/ow 安装浏览器`
> 装一套自己的（首次一次性，约 750 MB）。
> 之后出二维码，用大神 App 扫完确认，插件会在自己的浏览器里走完整登录流程，
> 把 `role_id` 和 `token` 直接写进「基础 → 大神账号」，聊天里只回一句「登录成功」。
> 只有在你不想让插件装浏览器、或想自己核对每个值时，才需要照下面完全手工做一遍。

## 概览

后端至少需要一个「大神账号」：一条 `role_id` + `token`。本插件在「基础 → 大神账号」里维护，也可以先用「账号批量导入」粘贴多条。

两个字段的含义：

- `role_id`：大神侧账号标识，与已绑定的战网 / Battle.net 账号对应
- `token`：大神业务令牌，后端用它访问上游接口

一般来说：

- `role_id` 对同一个已绑定账号通常比较稳定
- `token` 可能会过期，也可能会变化，但有效期很长

## 准备条件

- 你已经拥有网易大神账号
- 该大神账号已经绑定了目标战网 / Battle.net 账号
- 你可以正常登录大神网页，或者能打开大神内的相关活动页面
- 你知道如何通过 `F12` 打开浏览器开发者工具

## 第一步：登录大神

先登录大神账号：<https://ds.163.com/>

## 第二步：获取 role_id

可以从充值中心或守望先锋官网拿到，这里以充值中心为例：

1. 打开充值中心，进入守望先锋页面，确认已经绑定好战网
2. 按 `F12` 打开开发者工具
3. 切换到 `Network` 标签页
4. 按 `Ctrl+F5` 强制刷新页面
5. 搜索 `&role_id`
6. 复制属于你账号的数字值

## 第三步：获取 token

最方便的方式是复用页面上下文，让页面自己生成请求所需的签名字段。

在大神主页按下 `F12` 打开浏览器控制台，粘贴运行下面这段脚本，先把 `YOUR_ROLE_ID` 换成上一步拿到的 `role_id`：

```js
(async () => {
  const url = "https://inf.ds.163.com/v1/web/game/report/getReportToken";

  const payload = {
    appKey: "bn",
    roleId: "YOUR_ROLE_ID",
    server: "1",
    source: 1,
    type: "yearly",
  };

  function getCookie(name) {
    return (
      document.cookie
        .split("; ")
        .find((row) => row.startsWith(name + "="))
        ?.split("=")
        .slice(1)
        .join("=") || ""
    );
  }

  const body = JSON.stringify(payload);

  // 调用页面自身的签名模块生成请求签名
  const sigMod = await window.sig.default();
  const signRaw = sigMod.gen_sign(body);
  const signObj = JSON.parse(signRaw);

  const xsrf = getCookie("GL-XSRF-TOKEN");
  const uid = getCookie("GOD_UUID");
  const deviceId =
    localStorage.getItem("ns-client-id") ||
    localStorage.getItem("ds-website-uuid") ||
    "";

  console.log("body =", body);
  console.log("GL-CheckSum =", signObj.sign);
  console.log("GL-Nonce =", signObj.timestamp);
  console.log("GL-X-XSRF-TOKEN =", xsrf);
  console.log("GL-Uid =", uid);
  console.log("GL-DeviceId =", deviceId);

  const resp = await fetch(url, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json;charset=UTF-8",
      "GL-ClientType": "61",
      "GL-DeviceId": deviceId,
      "GL-Uid": uid,
      "GL-X-XSRF-TOKEN": xsrf,
      "GL-CheckSum": signObj.sign,
      "GL-Nonce": String(signObj.timestamp),
    },
    body,
  });

  const text = await resp.text();

  console.log("status =", resp.status);
  console.log("raw =", text);

  try {
    const json = JSON.parse(text);
    console.log("json =", json);
    console.log("role_id =", json?.result?.roleId || payload.roleId);
    console.log("token =", json?.result?.token || "");
  } catch (e) {
    console.log("not json");
  }
})();
```

请求成功时，返回大致如下：

```json
{
  "result": {
    "appKey": "bn",
    "roleId": "100000001",
    "server": "1",
    "day": "2026",
    "token": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
  },
  "code": 200,
  "errmsg": "OK"
}
```

其中 `result.token` 就是要填的 `token`。

## 第四步：填进插件

回到 AstrBot 的插件配置页，在「基础 → 大神账号」加一条：

- 名称：随便写，只用来区分
- `role_id`：第二步拿到的数字
- `token`：第三步拿到的长串

保存即可（保存会热重载插件，写进后端配置的凭据随之更新）。账号多可以继续加，能同时扛的查询也更多；也可以把多条用「账号批量导入」粘贴进去。

## 安全说明

以下内容都属于敏感信息：

- `token`
- 会话 Cookie
- XSRF 相关字段
- 请求签名字段

请不要：

- 提交到公开仓库
- 直接贴到公开 issue 或讨论区
- 在截图中不做遮挡就对外分享

如果这些内容已经泄露，建议立即退出登录并重新登录，使旧会话失效，然后重新获取凭据。
