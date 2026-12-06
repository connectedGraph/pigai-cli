# pigai-cli

批改网（pigai.org）命令行工具：不打开浏览器完成登录、查看作业、提交作文，以及免登录评分 / AI 检测。

```
pigai login          账号密码登录（RSA 加密，Referer 校验）
pigai wxlogin        微信扫码登录（终端二维码 + 图片）
pigai whoami         查看当前登录用户
pigai list           列出我的作业
pigai show <rid>     查看作文号要求
pigai submit <rid> -f essay.txt  提交作文并等待分析
pigai result <eid>   查看分数
pigai grade -f essay.txt         免登录批改（公开快速体验接口）
pigai checkgpt essay.txt         AI 检测（旧 checkGTP2 接口）
pigai logout / debug <url>
```

## 依赖

- Python 3.9+
- `requests`、`cryptography`、`beautifulsoup4`、`lxml`（本机已装）
- 可选 `Pillow`：在终端打印二维码

## 安装

```bash
cd pigai-cli
./install.sh            # 软链到 ~/.local/bin/pigai
pigai --help
```

会话保存在 `~/.config/pigai-cli/cookies.json`（600）。可用 `PIGAI_CONFIG_DIR` 覆盖。
仓库里不含任何账号、密码或会话文件；登录凭据只在你本机的配置目录里。

## License

MIT

## 登录方式

### 1. 账号密码（推荐）

```bash
pigai login          # 交互输入
pigai login -u 手机号或邮箱
```

实测要点：

- 登录入口 `POST https://www.pigai.org/index.php?a=login`
- 表单字段：`username`、`password`（留空）、`password_encrypt`（RSA 加密后的 base64）、`remember=1`、`checkhash`（留空即可）
- **必须带 `Referer: https://www.pigai.org/`**，否则返回「请在正确的入口登录」
- RSA 公钥在登录页 `https://cdn.pigai.org/res/2013/2020.js` 的 `encrypt()` 里，PKCS#1 v1.5：

  ```
  MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCYlII16dSwQErDgjIl8BzU4NEL2IzvyWiL
  Nxie3mkpw6eseF/iUVb3bisAFH+lzgnrv/mBOKUMkbqtW2+8en/6r0hj6ctvGT+UOtg4P5LF/jxk
  bE+cA2fVJK2RaBzeEEbrKOvauVnGkEOvPVl1/NK4NgeN6aSPIK9ECfXcjlEOHwIDAQAB
  ```
- 失败：`302 → /index.php?a=psw_error&u=<用户名>`
- 成功：`302` 到站内页面，并写入 `PHPSESSID`、`_JUKU_USER`（URL 编码的 JSON，含 uid/昵称/学校/班级/学号）
- 判断登录是否有效：看有没有 `_JUKU_USER` cookie，或 `GET /index.php?c=write` 是否返回登录提示。
  注意 `GET /index.php?c=api&a=userinfo` 需要额外参数（只带 action 会返回 `{"error":102,"errorMsg":"必要参数缺失"}`），不能拿来当登录校验。

### 2. 微信扫码

```bash
pigai wxlogin                 # 终端打印二维码 + 保存图片
pigai wxlogin --out qr.jpg    # 只存图片
```

流程（已逆向，勿改参数）：

1. 微信开放平台 `appid=wxbf58f347fef4fe8a`，`scope=snsapi_login`
2. `redirect_uri=https://www.pigai.org/d3/weixin/login.php`，`state=www.pigai.org`
3. 打开 `https://open.weixin.qq.com/connect/qrconnect?...`，页面里有 `/connect/qrcode/<uuid>`
4. 二维码图片：`https://open.weixin.qq.com/connect/qrcode/<uuid>`
5. 长轮询：`https://long.open.weixin.qq.com/connect/l/qrconnect?uuid=<uuid>&_=<ms>`
   - `wx_errcode=408` 未扫；`404` 已扫待确认；`405` 已确认
   - 确认后返回 `window.wx_code='...'`
6. 带 code 访问 `https://www.pigai.org/d3/weixin/login.php?code=...&state=www.pigai.org`，即建立批改网会话

二维码约 5 分钟过期，过期重新生成即可。

> 授权类二维码**必须用微信「扫一扫」实拍**，微信不支持从相册导入识别（客户端会校验扫码来源）。所以扫码时人必须在有摄像头的设备前；原因和原理见 `~/notes/2026-12-06-微信扫码登录为何不能用相册.md`。

## 作业 / 提交（接口来自站点 JS）

| 功能 | 请求 |
|---|---|
| 我的作业列表 | `GET /index.php?c=write` |
| 作业详情/作答页 | `GET /index.php?c=write&a=writeFrom&rid=<rid>` |
| 保存并分析 | `POST /index.php?c=ajax&a=postSave` |
| 启动分析 | `POST /index.php?c=ajax&a=processStartIcomet` (`eid`) |
| 结果页 | `GET /index.php?c=v2&a=view&eid=<eid>` |

`postSave` 字段（以作答页 `#dafen` 的点击处理为准）：

```
utContent=<encodeURIComponent(正文)>
utTitle=<encodeURIComponent(标题)>
bzold=  bz=  fileName=  filePath=
rid=<作文号>  eid=<草稿id，新作文为空>
type=0  utype=  gao=1  uncheck=
tiku_id=0  engine=  autoDel=
fromCode=<页面里的 _fromCode，例如 171510>
stu_class=<encodeURIComponent(班级选项值)，页面有下拉时>
```

返回 `eid=<数字>` 即保存成功。随后站点页面会调用 `processStartIcomet` 启动分析
（入队响应形如 `{"s":"start","key":"Z<eid>_<uid>_2",...}`），分析完成后结果页 `#rescoreTxt` 里是分数。

站点自己的 JS 会对内容做**两次 URL 编码**（`encodeURIComponent` + jQuery 表单编码），CLI 已按此处理。

> 已实测：微信扫码登录 → `list` → `submit 10`（自测作文）→ eid 238846677 → 73 分。
> 若站点改版导致解析失败，用 `pigai show <rid> --dump page.html` 抓原页排查。

## 免登录能力

### 公开批改（快速体验）

`pigai grade -f essay.txt`

```
GET /index.php?c=api&a=pStart&key=<30位随机>&title=...&comcontext=<encodeURIComponent(正文)>&kpu=
GET /index.php?c=api&a=pEnd&key=<同一key>     # 轮询，返回 JSONP 括号包着的 JSON
```

返回：`score`、`score_cat`（分项 HTML）、`sentences`（按句点评 HTML）、`info.cate_score`、`info.pingyu`。
实测 720 词也能批（网页文案写 500 词上限）。一般 5~15 秒出结果，偶尔排队。

### AI 检测（/gpt8000/chatgpt/check）

`pigai checkgpt essay.txt [-m sentence|para|whole]`

这个分类服务本身是 FastAPI，`/gpt8000/openapi.json` 只有两个方法，但组合出三种用法：

| 模式 | 请求 | 含义 |
|---|---|---|
| `whole` | `GET /gpt8000/chatgpt/check?snt=<整篇>` | 综合判定，整篇一个 label+score |
| `para` | `POST`，body 为按**换行切段**的 JSON 数组 | 逐段判定（教师端 `/pl/checkGPT/<eid>` 的口径） |
| `sentence` | `POST`，body 为按**句号切句**的 JSON 数组 | 逐句判定（`checkGTP2` 原口径，默认） |

请求头必须带 `Origin: https://www.pigai.org`，否则 openresty 直接 403。

返回：

- 单条：`{"label":"Human","score":0.9926}`
- 批量：`[[{"label":"Human","score":0.98}], ...]`

`checkGTP2` 的 total 口径：只把 `label == "ChatGPT"` 的 `score*1000` 累加，再除以行数。
CLI 同时打印每行判定和这个总分；`whole` 模式额外打印「整篇 AI 概率」。

### 新检测接口（不稳定）

`GET /xgptdetect?text=<encodeURIComponent(正文)，空格换成 +>`
实测目前多返回 504（上游超时），保留为已知接口。它走的是另一套（LLM）综合判定。

## 其他发现

- 站点还存在官方 Open API：`http://api.pigai.org`（OAuth2 `client_credentials`，需机构申请的 App key/secret），个人账号用不上。
- 老 `c=api` 控制器：`a=userinfo`（会话查询）、`a=pStart/pEnd`（公开批改）、`a=login`（返回「密钥有误」，需要内部密钥，未破解）、`a=index` 是口令表单。
- 教师端 SPA `/pl/checkGPT/<eid>`（Vue）里，检测就是把文章 `split("\n")` 成段落，POST 到 `/gpt8000/chatgpt/check`，逐段标「第 N 段」再算均值。
- SPA 还带一个 API 登录：`POST /api-sentbase?action=login&key=SE9mpdwTPxyKGUvJb9vrVfYlwX803YcH&type=json`，
  body 为 `email_encrypt` + `password_encrypt`（同一个 RSA 公钥），成功会返回 `re` 字段；可作账密登录的接口版备选。
- 登录表单里的 `checkhash` 当前为空也能通过；真正卡住的是 Referer。

## 已知问题

- `xgptdetect` 上游 504。
- `gpt8000` 缺 Origin 会 403。
- 快速体验偶发排队，`grade --timeout` 可调大。
- 很短的作文结果页只显示等级（如「不及格」）而没有数字分，`result` 会显示等级。
- 账号密码登录需账号本身密码正确；学生号 + 错密码会走 `psw_error`。

## 自测沙盒：反复改同一篇

「自测作文」（rid=10）可以当练习沙盒，不占老师作业：

```bash
# 第一次提交，记下返回的 eid
pigai submit 10 -f draft.txt --wait 120

# 之后带着同一个 eid 反复提交，评分会更新，不会新建作文
pigai submit 10 -f draft_v2.txt --eid <eid> --wait 120
```

实测：同一篇自测作文从 73 分改到 91 分，eid 不变。
配合 `pigai grade` / `pigai checkgpt` 可以在提交前把写作分和 AI 分都调好，最后再把终稿交到真实作业。
