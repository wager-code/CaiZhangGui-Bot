# SixCount

SixCount 是本机微信统计工作台。当前实现会话名单、期号、消息收录、人工核对、开奖、命中明细、特码逐号风险和图片总结。

## 启动工作台

Windows 可双击 `dist/SixCount/SixCount.exe` 打开本机工作台。含微信 SDK 的版本会自动启用后台回执，并继续使用 EXE 同级的 `local/sixcount.sqlite3`。保留这个账本和 `_internal` 目录。只收录可加 `--read-only`，只开网页可加 `--dashboard-only`。默认端口占用时会自动选择空闲端口，也可用 `--port` 指定。关闭时在启动窗口按 Ctrl+C。

从源码运行时可双击 `start-sixcount.cmd`，需要 Python 3.12 和微信连接器依赖。

也可单独启动网页。工作台和 SQLite 账本不需要第三方库。

```powershell
python -B -X utf8 tools/serve.py
```

打开 `http://127.0.0.1:8765`。用 `--demo` 启动会加载独立演示账本 `local/demo.sqlite3`。新建的演示账本使用 2026-11-23 新澳 2026327 期，统计 749、赔付 1,550、返水 30，净额 −831。

1. 新建地区和期号。同一个地区同时只能有一期处于收录中。
2. 在「会话名单」只启用要统计的好友和群。未建立微信绑定的会话也能从工作台手动录入。
3. 录入消息后，在「入账明细」展开原文。有歧义时去「待核对」修正，原文始终保留。已经截止的原账期不会被替换为新一期。
4. 点「同步开奖」或录入六个平码及一个特码。成功保存后截止本期，并显示逐项命中、赔付、返水和净额。
5. 「特码逐号风险」按历史快照计算特码池的 49 种情景，查看单号时同时列出金额、赔付与净额。网页下载和微信发送的图片总结使用同一版式及结算数据。每张图片最多 100 笔，按实际笔数选用栏数和页数，跨页序号连续，最后一张显示整期赔付、返水和净额。

后台只在本机回环地址提供服务。工作台的数据保存在 `local/sixcount.sqlite3`，可用 `--db` 指定其他本机文件。跨设备账户与账本同步、飞单及全玩法最差情景仍在后续范围。

### 新澳与香港开奖

默认读取两个第三方开奖历史页。使用完整七位期号，例如 `2026327`。仅当两个页面都列出该期、日期相同且七个号码一致时，系统保存并记录来源。源不可用、同一期冲突或开奖尚未出现时，页面会显示失败并保留现有数据。

一键启动会每两分钟分别检查当前未录入结果的新澳与香港期号。若已填写开奖日期，则从当地开奖日期当天开始检查。打不开来源、结果缺失或冲突时，后台保留上次检查时间和原因，可手动核对。用 `--no-auto-draw` 可关闭自动检查。单独运行 `tools/serve.py` 时，通过 `--auto-draw` 开启。

- [饕餮开奖网 · 新澳历史](https://www.taotielhc.cc/lottery/xam_lhc/history)
- [新澳 AI 智算 · 最近 30 期](https://1386668.com/tools/trend/xinao/)
- [香港赛马会开奖结果](https://bet.hkjc.com/ch/marksix/results)

香港选择「香港」地区，期号填写例如 `26/123` 或 `2026/123`。默认从香港赛马会最近 20 期的公开开奖结果中精确匹配年份和期号。只导入已公布结果，先保存六个平码，再保存特别号码。香港和新澳各自统计、截止和结算。

可用 `SIXCOUNT_MACAU_DRAW_URL`、`SIXCOUNT_OLD_MACAU_DRAW_URL`、`SIXCOUNT_HK_DRAW_URL` 指定自己的 HTTPS JSON 源。新澳的自动检查始终执行双源核对。地址可用 `{issue}` 占位符。返回一条记录或记录数组，约定如下。

```json
{"region":"Macau","issue":"2026327","date":"2026-11-23","numbers":[21,49,7,41,46,36,45]}
```

### 指定会话的微信连接器

连接器使用 Windows 电脑微信、[`wechatauto-replica`](https://github.com/fanyuantaier/wechatauto-replica) 和 Pillow。此前版本在电脑微信 4.1.15.56 上通过单群新消息入账、自动文字回执及 PNG 发送验收。

```powershell
python -m pip install wechatauto-replica==1.3.0.1 Pillow
python -B -X utf8 tools/wechat_connector.py --resolve "此处填你要绑定的群聊名称"
python -B -X utf8 tools/wechat_connector.py
```

将解析出来的会话标识填入后台的对应会话并启用。连接器只读取名单中的已绑定会话。一键启动会在名单变化后重新加载绑定。单独运行连接器时新增或重绑需重启。每条入账前复核名单和会话标识，停用会话立即阻止后续入账。若后台使用自定义 `--db`，连接器也要指定同一个路径。

电脑微信保持登录和联网即可后台收录。启动监听无需打开微信主窗。只收录时运行上面的命令。

首次启用会话时，以当前最新消息为起点。之后连接器把已处理的进度存在账本中，重启后继续读取微信本机仍保留的新消息。收到得太晚或账期已截止的流水进待核对。停用再启用会话时重新建立起点。

连接器运行时，Windows 右下角显示 SixCount 托盘图标。若图标被收起，点任务栏的「^」即可找到。绿色表示当前 Windows 用户的电脑微信在运行，且已绑定会话最近都能读库。黄色表示正在检查。红色表示电脑微信未运行、读库出错或有会话在 15 秒内没有成功轮询。鼠标悬停可看最近读库和新消息的时间，启用回复时也显示待发和待核对数量。绿色反映本机接收状态。停止连接器时图标消失。

一键启动时，只在开启「允许自动回执和群指令」的会话发送回执。单独运行连接器还须加 `--reply`。新消息成功入账时会保存待发回执，例如「收单 + 20」，其中 20 为该条消息的下注总额。报表、总结和图片总结只接受已配置查询人的指令，并绑定原会话和期号。报表图片使用 Windows 中文字体生成分页 PNG。

在会话名单的群聊编辑页填写「费率代理微信标识」，并开启群指令。代理在本群发 `设置费率`，复制机器人返回的整份费率单，修改数字并直接发回群里。例如 `特码=47/0.05` 表示默认 47 倍、水位 5%。特码默认选 46 或 47 倍，也可在单条消息中注明 `46倍` 或 `47倍`。省略该项水位则使用单上的默认水位。统一水位 `*` 表示保留各项设置，也可填写一个水位覆盖所有玩法。校验并保存后机器人回复 `已保存费率`。新入账使用本群费率，历史订单保留自己的参数。当模板已过时或来自其他群时，代理可以重新发 `设置费率` 获取当前模板。

新单和费率单使用用户确认的玩法表，赔率均含本金。其他旧玩法的记录仍可按原快照查询、结算和导出。

后台模式支持电脑微信 4.2.0.53 最小化和缩到托盘时收录、发送回执。连接器同时核对已登录账号和微信核心指纹。SDK 待连接或版本不符时，回执留在待发队列。已经尝试发送且结果不明确时，账单标为「回执待核对」。每笔回执只自动提交一次。兼容其他工作方式时可加 `--foreground-replies`，打开对应的微信会话并留空输入框后发送。

后台回执使用 `wechatbot_api 0.1.0.dev19`。按该 SDK 的非商业许可在本机安装发行包中的对应 wheel。打包前装好 SDK，PyInstaller 会收集同一环境中的运行时。SDK 说明和适用范围参见 [wechatbot v0.13.1 SDK 文档](https://github.com/PorkLittleHamburger/wechatbot/tree/v0.13.1/vendor/wechatbot_api)。

```powershell
python -B -X utf8 tools/start_sixcount.py --background-replies
.\dist\SixCount\SixCount.exe
```

单独运行连接器时请使用 `--reply --background-replies`。托盘悬停另显示后台发送的连接状态。

### 备份及 Windows 打包

备份和恢复均生成一个新的账本文件，校验 SQLite 完整性。恢复后可通过 `--db` 打开新文件核对历史、待发回执和读取进度。

```powershell
python tools/ledger_backup.py backup local/sixcount.sqlite3 local/backup.sqlite3
python tools/ledger_backup.py restore local/backup.sqlite3 local/restored.sqlite3
python -m pip install pyinstaller
python -m PyInstaller --workpath local/packaging-work tools/sixcount.spec
```

打包后运行 `dist/SixCount/SixCount.exe`。换电脑时复制整个 `SixCount` 目录并携带已校验的账本备份。在新电脑安装兼容的电脑微信，用原微信号登录，然后核对已绑定会话。换机后的消息补录范围取决于新电脑微信同步到本机的历史。EXE 的默认账本在同目录的 `local/sixcount.sqlite3`，也可通过 `--db` 指定。EXE 支持 `backup`、`restore` 和 `--resolve`。图片总结使用新电脑已安装的中文字体。

### 验证

```powershell
python -B -X utf8 -m unittest discover -s tests -v
python -B -X utf8 tools/verify_knowledge.py
```

## 阅读入口

- [已确认需求与待决定项](docs/01-需求与边界.md)
- [关键词、自动回复与处理流程](docs/02-关键词与回复.md)
- [用户提供资料的证据分析](docs/03-参考证据分析.md)
- [飞单账务、赔率与风险](docs/04-账务与风险.md)
- [实施顺序和验收清单](docs/05-实施与验收.md)
- [原文、规范写法、识别知识库](knowledge/recognition/README.md)
- [识别核心接入与迁入范围](docs/06-识别核心接入.md)
- [迁入来源与摘要](knowledge/provenance.json)
- [本次检查结果](knowledge/validation.json)

## 本地查看原文识别结果

需要Python 3.12，无第三方依赖。在仓库根目录运行：

```text
python -B -X utf8 tools/recognize.py --text "香港：07.18各20"
python -B -X utf8 tools/verify_knowledge.py
```

第一个命令输出原文、规则预处理文本、地区、结构化明细及四池金额，不写账本、不联网、不发微信。预处理文本不冒充AI规范化。第二个命令检查知识库种子的原文/规范文本在多配置下等价、人工复核拦截和基本金额对象。

飞单的既有设计约定是登记即生效，无需接手人确认。历史需求文档仍保留原本的确认范围及证据。
