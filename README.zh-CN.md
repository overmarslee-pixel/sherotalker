# SheroTalker

macOS 上的本地文字转语音工具。粘贴文字，得到**一个** MP3。不要 API key，不上传，装好后断网也能用。

底层是 [Kokoro v1.1-zh](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh) —— 一个 8200 万参数的中文语音模型，通过 ONNX Runtime 在本机 CPU 上跑。

[English](README.md)

---

## 这个项目是什么

SheroTalker **不是**新的语音引擎。它做的是把上游那些麻烦事收拾干净：一键安装、能扛住长文的处理流程、一个不添乱的界面。

模型负责发声，本项目负责周边：

- **一键安装**。双击 `install.command`，它自己找 Python 3.10+、建虚拟环境、装依赖、下 210MB 模型、合成一句话自检，最后生成 `SheroTalker.app`。之后不用碰终端。
- **长文真的能跑**。按中文标点切句，逐句合成，每累计 60 秒音频就先编码落盘。半小时的朗读不吃满内存，也不会让浏览器请求超时。
- **进度是真的**。合成跑在后台任务里，页面轮询显示 `已完成 12 / 60 句` 和进度条，不是那种转圈转到你怀疑人生的假进度。
- **文字不出这台机器**。Flask 只监听 `127.0.0.1`，推理全在本地。装完之后把网线拔了照样用。

## 环境要求

- macOS 11 及以上（Apple Silicon / Intel 都行）
- Python 3.10+（3.12 上验证过）
- 约 600MB 磁盘：模型 210MB，虚拟环境约 350MB
- **只有安装时需要联网**

## 安装

```bash
git clone https://github.com/overmarslee-pixel/sherotalker.git
cd sherotalker
```

然后双击 `install.command`。

macOS 若提示"无法打开，因为来自身份不明的开发者"：右键 → 打开 → 再点打开。

习惯终端的话：

```bash
chmod +x install.command build-app.sh
./install.command
```

跑完会得到 `SheroTalker.app`，可以拖到 `/Applications`。App 和数据是分离的，挪 App 不影响历史记录。

### 移了位置之后双击没反应

这是 LaunchServices 还记着旧路径，不是程序坏了。重新注册一次：

```bash
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f /Applications/SheroTalker.app
open /Applications/SheroTalker.app
```

## 使用

1. 双击 `SheroTalker.app`，浏览器自动打开 `http://127.0.0.1:8520`
2. 粘贴文字，或导入 UTF-8 编码的 `.txt`
3. 选音色、调语速（0.70x – 1.40x），点「生成语音」
4. 试听，下载 MP3

长文最终是**一个** MP3，不是一堆碎片文件。

## 音色

| 名称 | 模型 ID | 听感 |
|---|---|---|
| 叙述 | `zf_079` | 中低音，稳。适合长文。 |
| 明亮 | `zf_047` | 偏亮，语速感稍快。 |
| 柔和 | `zf_027` | 柔和，适合散文随笔。 |
| 沉稳 | `zf_001` | 低沉均匀，纪录片旁白。 |

这四个是模型自带的合成声线，**不是真人声音克隆**。只支持普通话。

## 文件都在哪

```
~/Library/Application Support/SheroTalker/
├── models/     语音模型（210MB，删了要重下）
├── venv/       Python 依赖环境
├── history/    生成的 MP3 + index.json
└── logs/       server.log
```

历史记录面板里的「打开文件夹」按钮直接跳转到这里。

## 工作原理

```
文字
  → misaki（中文 G2P）      汉字转音素，处理数字和中外混排
  → Kokoro 82M（ONNX fp16） 本机 CPU 推理 → 24kHz 波形
  → lameenc                 流式编码 MP3，64kbps 单声道
  → history/<时间戳>.mp3
```

Web 层是 Flask 加一个小异步队列：`POST /api/tts` 立刻返回任务 id，页面轮询 `/api/progress/<id>`，完成后的文件从磁盘直出。

二次开发要注意两个坑：

- `kokoro-onnx` 0.6.x 把词表内嵌进 ONNX 文件了，**不需要**单独的 `config.json`。网上老教程让你下的那个地址现在 404。
- `misaki` 的 `ZHG2P` 在 0.7 到 0.9 之间换了签名：旧版要传 `version="1.1"` 并返回 `(phonemes, tokens)` 元组，新版不接参数、直接返回字符串。代码里两种都兼容了。

## 做不到什么

说清楚，免得用错地方：

- **只支持普通话**，没有粤语、方言、其他语言
- **只有四个固定音色**，不能克隆声音，不能喂参考音频
- **没有情绪控制**，只能调语速
- **一次一个说话人**，多人对话得分别生成再自己拼
- **只出 MP3**，没有 WAV、没有字幕时间轴
- **只为 macOS 打包**。Python 那部分本身跨平台，但只有 macOS 的安装与打包脚本，Linux 未测试

## 许可

代码：[MIT](LICENSE)

上游依赖：

| 组件 | 许可 |
|---|---|
| [Kokoro-82M-v1.1-zh](https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh)（模型） | Apache 2.0 |
| [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) | MIT |
| [misaki](https://github.com/hexgrad/misaki) | Apache 2.0 |
| [onnxruntime](https://github.com/microsoft/onnxruntime) | MIT |
| [soundfile](https://github.com/bastibe/python-soundfile) | BSD 3-Clause |
| [flask](https://github.com/pallets/flask) | BSD 3-Clause |

注意：`phonemizer`（kokoro-onnx 带进来的，GPLv3+）和 `lameenc`（LGPL-3.0）是 pip 安装的运行时依赖，**不在本仓库里分发**。保持这个状态——不要把虚拟环境打进仓库，也不要发布 PyInstaller 单文件二进制，否则许可性质就变了。

模型文件在安装时从 kokoro-onnx 官方 release 下载，仓库不包含权重。
