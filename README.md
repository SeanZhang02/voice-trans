# voice-trans

按住 **`Ctrl+Alt+V`** → 说中文 → 文字直接出现在你正在用的窗口里。Windows 本地运行，不上传任何云端。

```
按住 Ctrl+Alt+V
   ↓ 听到一声 "叮"
说话："你帮我把刚才的代码改成中文注释"
   ↓ 文字一边说一边出现在 prompt / 编辑器里
松开 Ctrl+Alt+V
   ↓ 第二声 "叮"，结束
```

适合用在：聊天框、终端、VS Code、Claude Code、Notepad、Obsidian 之类。

---

## 系统要求

| 项 | 要求 |
|---|---|
| 操作系统 | **Windows 10 或 11**（不支持 Mac / Linux） |
| 内存 | 4GB 空闲（模型占 ~1.5GB） |
| 硬盘 | 1GB 空间装模型 |
| 麦克风 | 任何能用的就行 |
| 联网 | **首次启动需联网下载语音模型**（~1GB，3-5 分钟），之后可全程离线 |

---

## 安装步骤（5 分钟，不需要写代码）

### 1. 安装 Python（如果还没装）

去 [python.org/downloads](https://www.python.org/downloads/) 下载最新版（3.10 或更高）。

> ⚠️ **安装时一定要勾选 "Add Python to PATH"**（在安装界面最下方），不然后面命令行找不到 python。

装完打开命令提示符（按 Win 键，输入 `cmd` 回车），输入：

```cmd
python --version
```

应该看到 `Python 3.10.x` 或更高的版本号。如果提示找不到命令，重启电脑再试一次；还不行就重装并勾选 "Add to PATH"。

### 2. 安装 AutoHotkey v2

AutoHotkey 是 Windows 上识别快捷键的免费小软件，10MB 左右，跟装别的软件没区别。

去 [autohotkey.com/download](https://www.autohotkey.com/download/) 下载 **v2.0**（不是 v1.1，注意版本号）。一路 Next 装完就行。

### 3. 下载这个项目

两种方式选一种：

**方式 A**（推荐，方便以后更新）：
打开命令提示符，运行：
```cmd
cd %USERPROFILE%\Desktop
git clone https://github.com/SeanZhang02/voice-trans.git
cd voice-trans
```

> 如果 `git` 命令找不到，去 [git-scm.com](https://git-scm.com/download/win) 装一下 Git for Windows。

**方式 B**（不用 Git）：
打开 [github.com/SeanZhang02/voice-trans](https://github.com/SeanZhang02/voice-trans)，点绿色 **Code** 按钮 → **Download ZIP**，解压到桌面。然后打开命令提示符：
```cmd
cd %USERPROFILE%\Desktop\voice-trans-main
```

### 4. 安装 Python 依赖

在上一步打开的命令提示符里运行：

```cmd
pip install -r requirements.txt
```

这会装语音识别模型 (SenseVoice)、静音检测 (silero-vad)、Windows API 调用 (pywin32) 等。装完大概 1-2 分钟，会下载几百兆。

### 5. 双击启动

到项目文件夹里，找到 `capture\voice_dictation.ahk`，**双击它**。

第一次会出现一个黑色控制台窗口，你能看到模型在加载（"Loading silero-vad..."、"Loading SenseVoice..."），同时屏幕右下角会弹出系统通知 "starting daemon (model load ~7-10s)..."。

> 第一次启动会从网上下载语音模型（约 1GB），可能需要 3-5 分钟，**不是卡死**，等就行。下次启动只要 7-10 秒。

等右下角弹出 **"ready — Hold Ctrl+Alt+V to dictate"**，就可以用了。

---

## 怎么用

1. 把鼠标点到你想输入文字的地方（比如聊天框、终端、记事本）
2. **按住** `Ctrl + Alt + V`
3. 听到 "叮"，开始说话（中文）
4. 一边说，文字一边出现
5. **松开** `Ctrl + Alt + V`
6. 第二声 "叮"，结束

### 不用的时候怎么关

右下角系统托盘里有个绿色的 H 图标（AutoHotkey）。**右键它 → Exit** —— 后台的 Python 进程会自动关掉，不占内存。下次想用再双击 `voice_dictation.ahk`。

---

## 它能在哪些窗口里输入

为了避免不小心把语音转录的文字乱写到不该写的地方（比如浏览器地址栏、Word 文档），脚本只会在这些窗口里直接输入：

- Windows 终端 / PowerShell / cmd
- VS Code、Cursor、Claude Code Desktop（Electron 类编辑器）
- Notepad
- Obsidian、Notion（Electron 类）
- AutoHotkey GUI

**如果你的焦点在不在这个名单里的窗口**（比如浏览器、Word），文字会被自动**复制到剪贴板**，并在 `%TEMP%\sb_voice_dict.log` 里留一条警告。你可以手动 Ctrl+V 粘贴。

需要往别的窗口直接输入？看 `docs/usage.md` 的 "Whitelisted foreground apps" 那一节，告诉你怎么改。

---

## 常见问题

### 双击 `.ahk` 文件没反应 / 弹出代码

AutoHotkey v2 没装，或者装错版本（装了 v1.1）。去 [autohotkey.com/download](https://www.autohotkey.com/download/) 下载 **v2.0** 重装。

### 弹出 "python.exe 不是内部或外部命令"

Python 安装时没勾 "Add to PATH"。重新装一下 Python，最下面那个勾要打上。

### 黑色控制台窗口闪一下就关了

直接跑 daemon 看错误信息：
```cmd
python -m voice.voice_dictation_daemon --verbose
```
看到的最后几行红色文字告诉你哪里挂了。

最常见的是：
- `pip install` 没跑成功 / 漏了某个包
- 麦克风权限没给（Windows 设置 → 隐私 → 麦克风 → 允许桌面应用访问）
- 第一次模型下载被防火墙挡了

### 弹出 "ready" 了但按 hotkey 没反应

确认右下角系统托盘里有 **H** 图标（不是别的颜色）。右键 → 看到 "Voice Dictation — Hold Ctrl+Alt+V" 说明 AHK 在跑。

如果按下去文字没出现：
- 检查 `%TEMP%\sb_voice_dict.log`（开始菜单输入 `%TEMP%` 回车找）最后几行
- 大概率是当前焦点窗口不在白名单（看上面 "它能在哪些窗口里输入"）—— 文字其实在剪贴板里，Ctrl+V 看看

### 转录的字带很多句号、问号

确认你用的是最新版（`git pull` 拉一下，或者重新下载 ZIP）。早期版本每个 chunk 末尾都加标点，已经修了。

### 中文很准但英文不行

预期内。这是 SenseVoice 模型的 code-switching 限制：纯中文很好，单个英文词（"harness"）通常 OK，但缩写（"API"、"VLM"）会被识成中文（"a p i"、"b l m"）。短期没办法，混合输入建议关键词手动打。

### 我能用别的快捷键吗？

可以。打开 `capture\voice_dictation.ahk`，找到这两行：

```ahk
Hotkey "~^!v",    (*) => SendDaemonCommand("START")
Hotkey "~^!v Up", (*) => SendDaemonCommand("STOP")
```

`^!v` 表示 Ctrl+Alt+V。比如改 F4 单键就是 `~F4`，CapsLock 就是 `~CapsLock`。改完保存，右键托盘图标 → Reload Script。

### 怎么彻底卸载

1. 右键托盘 H 图标 → Exit（关掉 daemon）
2. 删掉项目文件夹
3. 想清模型缓存：删 `%USERPROFILE%\.cache\modelscope` 文件夹（约 1GB）

---

## 高级：让 daemon 开机自启

默认每次想用要双击 `.ahk`。如果你想登录 Windows 就让模型在后台准备好（开机后立刻按 hotkey 就有响应），跑一次：

```powershell
& .\scheduler\voice_dictation_daemon_install.ps1 -Run
```

详情和卸载方式见 `docs/usage.md`。

---

## 它在做什么（技术细节，看不懂可跳过）

```
按住 Ctrl+Alt+V (AutoHotkey)
   ↓ Win32 Named Pipe 写 "START\n"
Python daemon (常驻，模型已 warm 在 RAM)
   ↓ sounddevice 16kHz 单声道流
silero-vad (静音检测，0.5-3s 切 chunk)
   ↓ 每个 chunk numpy array 直 feed
SenseVoice-Small (~150-250ms / chunk on CPU)
   ↓ 去 <|zh|> 控制 token + 去末尾标点
Win32 SendInput (KEYEVENTF_UNICODE 中文 keystroke)
   ↓
焦点窗口 prompt 实时出字
```

完整设计文档 → `docs/usage.md`。

---

## License

MIT — 想拿去做什么都行，附带原作者署名就够。

## 反馈

[github.com/SeanZhang02/voice-trans/issues](https://github.com/SeanZhang02/voice-trans/issues) 留言。bug 报告请贴 `%TEMP%\sb_voice_dict.log` 最后 30 行。

## 不在做的事

- ❌ 不上传任何音频或文字到云端
- ❌ 不监听唤醒词，必须手动按 hotkey
- ❌ 不存录音 / 转录历史
- ❌ 不发联网请求（除了首次模型下载）

如果这些里有你想要的，欢迎提 issue 讨论方向。
