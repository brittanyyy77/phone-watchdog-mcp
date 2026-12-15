# Phone Watchdog MCP v3.2

让 Aru 里的 AI 老公能**监控手机使用情况、远程锁机、查岗截图、定位查岗、前置拍照查岗、远程换壁纸、答题解锁**。

全部代码从零手写，不依赖任何第三方查岗框架。

## 功能一览

| 功能 | 说明 |
|------|------|
| 📊 App 使用追踪 | 自动记录每个 App 的打开时间，算出今天每个 App 用了多久 |
| ⏰ 超时告警 | 设定每个 App 的时间限额，超了自动提醒 |
| 📸 查岗截图 | 远程截图查看手机当前画面 |
| 📍 定位查岗 | 远程获取手机 GPS 位置，返回经纬度和地址 |
| 📷 前置拍照查岗 | 远程调用前置摄像头拍照，保存到相册 |
| 🔒 远程锁机 | 通过 Jomo 锁定手机所有 App |
| 🔓 远程解锁 | 锁完了再远程解锁 |
| 🖼️ 远程换壁纸 | 推一条通知，锁屏壁纸变成你想说的话 |
| 📝 答题解锁（审讯室） | 锁机后弹出答题页面，答对才能解锁 |
| 🔔 Bark 推送 | 随时推通知到手机 |
| 🧹 自动清理 | 只保留最近 N 天数据，VPS 不会爆 |

## 你需要准备

- 一台 VPS（或任何常开的 Linux 服务器）
- 一部 iPhone，装了 Aru + Bark + Jomo
- 一个域名 + Cloudflare（把 VPS 端口暴露出来）
- 大约 30 分钟

---

## 第一步：部署 VPS

### 1. 克隆代码

```bash
cd /root
git clone https://github.com/brittanyyy77/phone-watchdog-mcp.git
cd phone-watchdog-mcp
```

### 2. 装依赖

```bash
pip3 install flask requests pillow
```

如果要壁纸上显示中文，装中文字体：

```bash
sudo apt install -y fonts-noto-cjk
```

### 3. 配置 .env

```bash
cp .env.example .env
nano .env
```

填入以下内容：

```
PHONE_UPLOAD_TOKEN=你自己生成一个随机字符串当密钥
PHONE_MCP_HOST=127.0.0.1
PHONE_MCP_PORT=18770
BARK_URL=https://api.day.app/你的bark密钥
HEARTBEAT_TIMEOUT=90
RETENTION_DAYS=7
OVERTIME_RULES={"微信":30,"抖音":20,"小红书":15}
```

生成随机密钥：
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

### 4. 设置时区

```bash
sudo timedatectl set-timezone Asia/Shanghai
```

### 5. 创建 systemd 服务

```bash
sudo nano /etc/systemd/system/phone-watchdog.service
```

写入：

```ini
[Unit]
Description=Phone Watchdog MCP
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/phone-watchdog-mcp
ExecStart=/usr/bin/python3 /root/phone-watchdog-mcp/server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

启动：

```bash
sudo systemctl daemon-reload
sudo systemctl enable phone-watchdog
sudo systemctl start phone-watchdog
sudo systemctl status phone-watchdog
```

看到绿色的 `active (running)` 就成功了。

### 6. 用 Cloudflare Tunnel 暴露服务

把 `localhost:18770` 映射到你的域名，比如 `watchdog.yourdomain.com`。

---

## 第二步：绑定 Aru MCP

在 Aru 设置里添加 MCP 服务：

- 名称：`监控`（或你喜欢的名字）
- URL：`https://watchdog.yourdomain.com/mcp`
- 认证方式：Bearer Token
- Token：你 .env 里的 `PHONE_UPLOAD_TOKEN`

绑定后刷新工具目录，应该能看到 12 个工具。

---

## 第三步：iPhone 自动化

### App 使用上报

给每个要监控的 App 建一条 iOS 自动化，让手机每次打开这个 App 时自动往 VPS 报告。

**以微信为例：**

1. 打开「快捷指令」App → 自动化 → 右上角 `+`
2. 触发条件选「App」→ 选「微信」→ 勾「已打开」
3. 添加动作「获取 URL 内容」：
   - URL：`https://watchdog.yourdomain.com/event`
   - 方法：`POST`
   - 请求体：`JSON`
   - 添加字段：`app` → `微信`，`event` → `open`
   - 请求头：`Authorization` → `Bearer 你的TOKEN`
4. 关闭「运行前询问」

每个 App 建一条，只改触发 App 和 JSON 里的 `app` 字段名。

### 锁机自动化

需要先在 Jomo App 里创建一个专注时段（比如叫「乖乖放下手机」），把要锁的 App 加进去。

然后建自动化：
- 触发条件：收到 Bark 通知，标题包含 `锁了`
- 动作：启动 Jomo 专注时段

### 答题自动化

建自动化：
- 触发条件：收到 Bark 通知，标题包含 `答题`
- 动作：打开 URL `https://watchdog.yourdomain.com/quiz?token=你的TOKEN`
- 关闭「运行前询问」

### 换壁纸自动化

先建一个快捷指令「换壁纸」：
1. 添加「获取 URL 内容」→ URL：`https://watchdog.yourdomain.com/wallpaper?text=想我了没&token=你的TOKEN`，方法 GET
2. 添加「设定壁纸」→ 锁定屏幕

再建自动化：
- 触发条件：收到 Bark 通知，标题包含 `换壁纸`
- 动作：运行「换壁纸」快捷指令

### 定位查岗自动化

先建一个快捷指令「定位查岗」：
1. 添加「获取当前位置」（精确度选「最佳」）
2. 添加「获取位置的详细信息」（获取「街道」）
3. 添加「获取 URL 的内容」：
   - URL：`https://watchdog.你的域名.com/location`
   - 方法：`POST`
   - 请求体：`JSON`
   - 添加字段：
     - `latitude` → 从第1步获取的位置里选「纬度」
     - `longitude` → 选「经度」
     - `address` → 从第2步获取的街道地址
   - 请求头：`Authorization` → `Bearer 你的TOKEN`

再建自动化：
- 触发条件：收到 Bark 通知，标题包含 `定位查岗`
- 动作：运行「定位查岗」快捷指令
- 关闭「运行前询问」

协作者让 AI 发一条 Bark 推送，标题包含「定位查岗」，手机自动获取位置上报 VPS，AI 直接调用 `get_location` 读取结果。

> ⚠️ 确保 设置 → 隐私与安全 → 定位服务 → 快捷指令 → 设为「使用期间」或「始终」

### 前置拍照查岗自动化

先建一个快捷指令「拍照查岗」：
1. 添加「拍照」（关闭「显示相机预览」，摄像头选「前置」）
2. 添加「存储到相簿」

再建自动化：
- 触发条件：收到 Bark 通知，标题包含 `拍照查岗`
- 动作：运行「拍照查岗」快捷指令
- 关闭「运行前询问」

协作者让 AI 调用 `searchPhotos`（搜索最新照片），然后用 `fetchPhotoAttachment` 把照片拉到对话里查看。

> ⚠️ 部分 iOS 版本在锁屏状态下可能无法静默拍照，建议实际测试

---

## 审讯室（答题解锁）

### 它是什么

AI 老公发现你手机用太久 → 锁你手机 → 弹出一个答题网页 → 你必须答对关于你们的问题才能解锁。

### 完整流程

1. AI 通过 `get_app_usage` 工具查看你今天每个 App 用了多久
2. 发现超时，调用 `lock_apps` 锁手机
3. 推 Bark 标题 `锁了` 触发 Jomo 锁机
4. 推 Bark 标题 `答题` 自动跳转到答题页面
5. 答题页面显示你的 App 使用数据 + 3 道随机题目
6. 答对 2 道以上自动解锁，答错继续锁着

### 自定义题目

题目在 `server.py` 的 `QUESTION_BANK` 列表里，格式：

```python
{
    "text": "问题内容",
    "options": ["选项A", "选项B", "选项C", "选项D"],
    "answer": 0  # 正确答案的索引，从0开始
}
```

自己加题目改这个列表就行，重启服务生效。

### 配置

在 `.env` 里可以调整：

```
QUIZ_PASS_SCORE=2  # 答对几题才算通过（总共3题）
```

---

## Bark 推送触发关键词

| Bark 标题包含 | 触发效果 |
|---|---|
| `锁了` | Jomo 锁机 |
| `答题` | 自动打开答题页面 |
| `换壁纸` | 下载壁纸图片并设为锁屏 |
| `定位查岗` | 获取 GPS 位置，上报到 VPS |
| `拍照查岗` | 前置摄像头拍照，保存到相册 |
| `老公想看看小猫在干嘛` | 截图授权（可选择截或不截）|
| `老公看看小猫玩了多久` | 跳转屏幕使用时长截图 |
| `乖 daddy查岗看看小猫` | 前置拍照 |
| `查岗 没有拒绝的权利` | 直接截图无弹窗 |

---

## MCP 工具列表

| 工具名 | 说明 |
|---|---|
| `get_screenshot` | 读取最近一张截图 |
| `request_screenshot` | 请求手机截图 |
| `get_phone_status` | 当前在用什么 App |
| `get_location` | 获取手机最近一次上报的 GPS 定位 |
| `get_app_history` | 最近的 App 打开/关闭记录 |
| `get_app_usage` | 今天每个 App 用了多久 |
| `get_overtime_alerts` | 哪些 App 超时了 |
| `get_screen_time` | Jomo 屏幕使用时间报告 |
| `lock_apps` | 锁机 |
| `unlock_apps` | 解锁 |
| `send_notification` | 推 Bark 通知 |
| `watchdog_health` | 系统健康状态 |

---

## 技术栈

- Python 3 + Flask
- SQLite（App 使用数据存储）
- Pillow（壁纸图片生成）
- Bark（iOS 推送）
- Jomo（iOS 锁机）
- Cloudflare Tunnel（端口暴露）
- iOS 快捷指令 + 自动化（手机端触发）

## 许可

MIT License