# 六叔统计机器人

六叔统计机器人提供微信收发、统计工作台和手机只读查账。当前实现会话名单、期号、消息收录、人工核对、开奖、命中明细、特码逐号风险和图片总结。

## 在另一台电脑继续开发

使用 Python 3.12，在终端克隆仓库并打开独立演示账本。

```powershell
git clone https://github.com/wager-code/SixCount.git
cd SixCount
python -B -X utf8 tools/serve.py --demo
```

运行测试时安装图片报表所需的 Pillow。

```powershell
python -m pip install Pillow
python -B -X utf8 -m unittest discover -s tests
```

配置微信监听、OCR、语音模型或打包 Windows EXE 时，参照下文各自的环境配置。迁移现有账本可使用下文的备份和恢复命令。

项目现状、代码入口、已验证范围和下一步见[项目交接](docs/07-项目交接.md)。

在一台 Ubuntu 服务器部署六叔和财掌柜，可使用[6syun 服务端组合安装包](server-suite/README.md)。两套客户端独立发布，共享识别案例在服务器预检和发布。

## 启动工作台

Windows 可双击 `dist/SixCount/SixCount.exe` 打开本机工作台。含微信 SDK 的版本会自动启用后台回执，并继续使用 EXE 同级的 `local/sixcount.sqlite3`。保留这个账本和 `_internal` 目录。只收录可加 `--read-only`，只开网页可加 `--dashboard-only`。默认端口占用时会自动选择空闲端口，也可用 `--port` 指定。关闭时在启动窗口按 Ctrl+C。

从源码运行时可双击 `start-sixcount.cmd`。脚本依次查找项目的 `local/venv`、`py -3.12` 和 PATH 中的 Python 3.12。使用微信连接器时，在脚本选用的 Python 环境内安装下文的依赖。

也可单独启动网页。工作台和 SQLite 账本不需要第三方库。

```powershell
python -B -X utf8 tools/serve.py
```

打开 `http://127.0.0.1:8765`。用 `--demo` 启动会加载独立演示账本 `local/demo.sqlite3`。新建的演示账本使用 2026-11-23 新澳 2026327 期，统计 749、赔付 1,550、返水 30，净额 −831。

1. 新建地区和期号。同一个地区同时只能有一期处于收录中。可为每期填写北京时间的截止时间，到时停止收录。收录中可修改或清空该时间。
2. 在「会话名单」只启用要统计的好友和群。点群旁的「查看费率」可看当前生效的各玩法赔率、返水和费率来源。未建立微信绑定的会话也能从工作台手动录入。
3. 录入消息后，在「入账明细」展开原文。有歧义时去「待核对」修正，原文始终保留。已经截止的原账期不会被替换为新一期。已入账订单可在开奖前改单或撤单，操作原因及前后内容可在「改单与撤单记录」查看。改单保留原账期及费率快照，跨地区的一则消息按整条处理。已发送的微信回执由操作者在原群说明更正。
4. 打开「开奖管理」或在「期次总览」采集开奖，也可以手动输入六个平码及一个特码。核对号码并确认保存后截止本期，并显示逐项命中、赔付、返水和净额。
5. 「特码逐号风险」按历史快照计算特码池的 49 种情景，查看单号时同时列出金额、赔付与净额。网页下载和微信发送的图片总结使用同一版式及结算数据。每张最多两列、100 笔。页首显示整期总额、返水、赔付、净额和本页笔数范围，末页附结算明细。
6. 「报表」先显示开奖状态，当前统计只列有金额的号码，按金额从高到低排列，每号一行显示金额和带正负号的试算净额。随后列出其他玩法明细、小计、总计和回水。「图片报表」将 49 个号码按试算净额从低到高排列，号码和生肖使用对应波色。金额在 PNG 长图中四舍五入显示为整数，排序沿用原净额。开奖前即可查看，已开奖时一并显示开奖号码和来源。
7. 「运行与回执」按会话显示连接、最近轮询、最近消息与入账，以及待发和待核对数。回执可按会话和状态筛选。发送结果待核对时，先检查原会话，再确认已送达、停止发送，或确认完全未发后重新排队。操作和原因留痕。
8. 「查单」可按会话、单号、原文、发送者和入账状态查历史记录。在微信里，已配置查询人发 `查单` 看本会话最近一条，发 `查单 #123` 查指定单号。

「全玩法试算」使用所选账期和会话的订单快照，对指定七球计算赔付与净额。固定六个平码时，遍历全部 43 个可用特码，并显示该范围的最差净额。另用所有特码及预算内的平码替换情景搜索更差净额。全局区间以每个特码下的赔付上限和已找到的情景为边界，两端一致时已证明全局最差。有有效飞单时，另显示自留的赔付敞口、固定平码最差及全局区间。试算不写入或替换开奖结果。

展开「入账明细」里的原单，可进入「飞单登记」。按金额或原明细金额的百分比分配给接手人，留空的赔率和返水沿用原单。登记后立即显示自留本金。撤销需填写原因，已开奖的飞单可查看历史。此步骤只记账，登记时没有微信发送操作。修改或撤销原单前，先撤销生效的飞单。

「接手人对账」汇总当前账期内各接手人的飞出本金、按已保存开奖估算的赔付及返水，并分开显示手工登记的实际收款、付款与撤销原因。接手方按登记快照做未舍入试算，独立佣金与舍入方式待确认。实际往来以登记记录为准。

本机工作台在回环地址提供管理操作。工作台的数据保存在 `local/sixcount.sqlite3`，可用 `--db` 指定其他本机文件。手机与其他电脑可通过下方独立入口查询同一份账本。

### 手机与电脑共用账本

在管理员工作台打开「客户账号 → 开通客户」，填写客户名称、登录账号和密码，再勾选一个或多个已登记的微信群。群可按名称或完整微信群 ID 查找。若列表缺群，先在「会话名单」登记群聊和群 ID。客户用账号密码登录 HTTPS 查账网页，可查看全部授权群汇总，或按单群、账期和单号查看只读账单。

一个微信群同一时间由一个网页客户账号管理。改群显示名保留原权限。把群转给另一客户时，先从原客户移除，再绑定新客户。新客户仅可查看换绑后入库的记录。初次绑定一个群时，该账号可查询此群已有账单。调整授权、重置密码或停用后，原会话在下一次请求时失效。管理员访问工作台使用本机入口或下文的 SSH 转发。

原访问码仍可通过「会话名单 → 手机查账账号」管理。经营者可查全账本，代理可查指定会话的订单和风险，访问码客户按会话与发送者标识查看本人订单，接手人按账本中登记的接手人名称查看本人对账和实际往来。有不同的接手人时，请在账本中使用可区分的名称。撤销访问码或把授权会话改绑到其他微信会话后，对应访问码及已登录会话在下一次请求时失效。

同一浏览器的查账标签页共用登录状态。登录或退出后，其他标签页会清空已显示的账单，并按当前登录状态重新读取。换号后从当前账号的第一页面开始查账。

手机查账入口通过显式启动的 HTTPS 服务连接同一 SQLite 文件，账本变更在其他设备刷新时可见。启动时指定本机监听地址、手机实际访问的主机名及设备信任的 TLS 证书。以下以本机证书和示例地址为例，证书及地址按使用环境填写。

```powershell
.\dist\SixCount\SixCount.exe portal serve --bind 192.168.1.10 --host sixcount.home.arpa --port 8766 --cert path\server.pem --key path\server-key.pem
```

访问命令输出的 HTTPS 地址。客户使用账号密码，已有访问码的用户点击「使用访问码登录」。采用自定义账本的本机工作台和查账服务都使用同一个 `--db` 路径。源码版可用 `python -B -X utf8 tools/start_sixcount.py portal serve` 加上相同参数。查账服务采用只读业务权限，本机工作台负责录单、改单、飞单和权限管理。经营者、代理的跨设备写入权限仍待确认。

通过反向代理提供公网查账时，可用 `--bind 127.0.0.1 --port 8766 --public-port 443`。`--host` 填公网查账域名，代理转发时保留浏览器的 `Host` 和 `Origin`。查账服务按配置的域名与对外端口校验请求。

### 服务器生成微信图片报表

将 Windows 客户端的 HTTPS 地址指向服务器上的连接器接口。查账入口和连接器接口使用同一份服务器账本。工作台继续绑定回环地址，公网查账域名转发到查账服务，客户端域名转发到连接器服务。

服务器上安装 Pillow。Linux 上设置 `SIXCOUNT_REPORT_FONT` 为支持中文的 TTF、TTC 或 OTF 文件的绝对路径。`SIXCOUNT_REPORT_BOLD_FONT` 可指定粗体，同一字体可用于两种字重。未配置时沿用 Windows 的系统中文字体。工作台导出 PNG 和微信图片报表使用同一套字体配置。

在服务器进程环境中提供 `SIXCOUNT_WORKER_TOKEN` 供设备连接器使用。原生桌面客户端使用客户账号和密码登录，服务器向该次登录签发限群会话。用工作台查看实际会话编号，每允许一个会话就加一个 `--chat`。以下为 Linux 环境的启动示例。

```sh
export SIXCOUNT_REPORT_FONT=/path/to/chinese-font.ttf
python3 -B -X utf8 tools/worker_server.py --db /path/to/sixcount.sqlite3 \
  --bind 127.0.0.1 --port 8770 --cert /path/to/server.pem --key /path/to/server-key.pem \
  --account configured-wechat-id --chat 1
```

### 新机一键部署

在 Ubuntu 24.04 或更新版本上解压六叔服务器部署包。复制 `tools/deploy.ubuntu.example.json` 为 `deploy.json`，填写查账域名、连接器域名、已在 Windows 登录的机器人微信标识和至少一个真实微信群 ID。`query_user` 和 `rate_agent` 可留空。默认端口为 `8765`、`8766`、`8770`，首次装机可在 `ports` 中用 `dashboard`、`portal`、`worker` 指定其他本机端口。

```bash
sudo bash tools/install_ubuntu.sh deploy.json
```

脚本从 Ubuntu 软件源安装 Python 依赖、中文字体和 OCR，建立专用服务账号、空账本和首个 Windows 登录账号，启用 `sixcount.service` 开机启动，并通过 HTTP 和带证书校验的 HTTPS 检查三个后端。重复执行相同配置会保留账本、密码、证书和已安装程序。添加或更换正式服务器程序请沿用下面的「版本更新」流程。语音模型仍按附件章节准备。

- 在宝塔的 Nginx 中为查账和连接器分别建立 HTTPS 站点。站点 `server` 块分别加 `include /etc/sixcount/baota-ledger.conf;` 和 `include /etc/sixcount/baota-worker.conf;`，移除对应站点已有的重复代理 `location /`，保留域名、HTTPS 证书和证书续期设置。公网 DNS 和公网证书由宝塔配置，这两份配置会验证本机后端证书。
- 管理工作台保持 `127.0.0.1:8765`，通过 SSH 转发访问。Windows 客户端导入 `/etc/sixcount/wechat-adapter.json`，用 `/etc/sixcount/desktop-credentials.json` 内的初始账号登录。后一个文件只供管理员读取。创建正式账期后，再用测试群和公网域名联调。
- 在配置里提供 `release_public_key`，填写受信的 RSA 公钥文件路径，脚本便同时启用签名包上传。可在首次安装后补填该字段并重跑同一安装命令。Windows 在线更新仍使用对应的 `local/update-public.pem`。
- 本机复查用 `sudo bash tools/install_ubuntu.sh --status`。程序在 `/opt/sixcount`，正式账本在 `/srv/sixcount-data`，发布状态、备份和日志在 `/var/lib/sixcount/releases`。

### Ubuntu 服务器启动顺序

在服务器上给桌面客户开通账号。以下示例把两个已启用的微信群分配给同一客户，两个群也需要包含在连接器服务的 `--chat` 参数中。命令会提示输入密码。授权记录同时保存会话编号和微信群 ID。群改名后继续生效，每个微信群只能分配给一个桌面客户。

```sh
python3 tools/desktop_accounts.py --db /srv/sixcount-data/sixcount.sqlite3 create --username customer01 --robot configured-wechat-id --chat 1 --chat 2
```

客户端双击 `SixCountDesktop.exe`，首次登录从「选择连接配置」导入含 `server`（HTTPS 地址）和 `account`（机器人微信 ID）的 JSON。使用私有 CA 时另填 `ca` 的 PEM 路径。原配置中的 `listen_only` 和群列表继续生效，省略 `chats` 时使用服务器为本账号授权的全部群。登录后从「微信列表」启动适配器，在「运行台」检查收发记录，在「群管理」编辑监听及自动回执。设置页可选择队列、验证服务器和退出账号。若原队列的历史绑定超出当前客户权限，可选择新的队列文件。服务器上的 `revoke --username customer01` 子命令可撤销该桌面账号。网页查账账号在工作台的「客户账号」管理。

解压服务器源码包后，在包的根目录执行命令。示例将业务账本放在 `/srv/sixcount-data/sixcount.sqlite3`。先给运行服务的用户配置该目录的读写权限。首次部署直接启动工作台即可建立账本。迁移旧账本时，先用 `python3 -B -X utf8 tools/ledger_backup.py restore /path/to/backup.sqlite3 /srv/sixcount-data/sixcount.sqlite3` 恢复，再启动工作台。需要生成中文微信报表时，先按上节配置 Pillow 和字体。

1. 在服务器终端启动回环工作台。

   ```sh
   python3 -B -X utf8 tools/serve.py --db /srv/sixcount-data/sixcount.sqlite3 --port 8765
   ```

   管理员可以通过 SSH 在电脑上访问工作台。把 `admin@server.example.com` 换成自己的 SSH 登录地址，在电脑上运行以下命令，再打开 `http://127.0.0.1:8765`。

   ```sh
   ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 admin@server.example.com
   ```

   在工作台建立账期并启用需要监听的会话，记录服务器会话编号及群 ID。使用「客户账号」开通网页客户并选择授权群。仍用访问码的角色可在「手机查账账号」创建访问码。

2. 在另一个服务器终端启动只读查账服务。`--host` 填浏览器实际访问的域名。`--cert` 和 `--key` 使用下节所述的回环服务证书和私钥。

   ```sh
   python3 -B -X utf8 tools/start_sixcount.py portal serve \
     --db /srv/sixcount-data/sixcount.sqlite3 --bind 127.0.0.1 --port 8766 \
     --host ledger.example.com --public-port 443 \
     --cert /path/to/backend.pem --key /path/to/backend-key.pem
   ```

3. 在第三个服务器终端配置 `SIXCOUNT_WORKER_TOKEN`，启动微信连接器接口。`--account` 填 Windows 客户端选择的机器人微信账号。每个获准会话对应一个 `--chat`，参数值为服务器会话编号。

   ```sh
   python3 -B -X utf8 tools/worker_server.py \
     --db /srv/sixcount-data/sixcount.sqlite3 --bind 127.0.0.1 --port 8770 \
     --cert /path/to/backend.pem --key /path/to/backend-key.pem \
     --account configured-wechat-id --chat 1
   ```

4. 将两个公网域名解析到服务器，配置下节的 Nginx HTTPS 入口，并用 `nginx -t` 检查配置。查账用户访问查账域名。Windows 客户端填写连接器域名，选好机器人与群后点击「测试连接」。先用测试群确认收发日志，再用手机按实际账号权限查账。

### Nginx 公网入口示例

两个域名分别代理只读查账和微信客户端接口。查账服务仍监听 `127.0.0.1:8766`，以 `--host ledger.example.com --public-port 443` 启动。连接器服务仍监听 `127.0.0.1:8770`。二者都使用同一个服务器账本。管理工作台单独监听回环地址。连接器域名开放 `/v1/account/` 下的新版接口及 `/v1/status` 连通性检查，其余路径返回 404。

例中的公网证书需要覆盖两个域名。回环服务的证书使用私有 CA 签发，证书的 SAN 包含 `sixcount-backend.internal`。将以下两个 `server` 块加入 Nginx 的 `http` 配置，替换域名和证书路径。

```nginx
server {
    listen 443 ssl;
    server_name ledger.example.com;
    ssl_certificate /etc/nginx/tls/sixcount-public.pem;
    ssl_certificate_key /etc/nginx/tls/sixcount-public-key.pem;

    location / {
        proxy_pass https://127.0.0.1:8766;
        proxy_set_header Host $http_host;
        proxy_set_header Origin $http_origin;
        proxy_ssl_server_name on;
        proxy_ssl_name sixcount-backend.internal;
        proxy_ssl_trusted_certificate /etc/nginx/tls/sixcount-private-ca.pem;
        proxy_ssl_verify on;
    }
}

server {
    listen 443 ssl;
    server_name worker.example.com;
    ssl_certificate /etc/nginx/tls/sixcount-public.pem;
    ssl_certificate_key /etc/nginx/tls/sixcount-public-key.pem;

    proxy_ssl_server_name on;
    proxy_ssl_name sixcount-backend.internal;
    proxy_ssl_trusted_certificate /etc/nginx/tls/sixcount-private-ca.pem;
    proxy_ssl_verify on;

    location /v1/account/ {
        proxy_pass https://127.0.0.1:8770;
    }

    location /v1/desktop/ {
        proxy_pass https://127.0.0.1:8770;
    }

    location = /v1/updates/windows {
        proxy_pass https://127.0.0.1:8770;
    }

    location ^~ /v1/updates/windows/ {
        proxy_pass https://127.0.0.1:8770;
    }

    location = /v1/status {
        proxy_pass https://127.0.0.1:8770;
    }

    location / { return 404; }
}
```

Windows 连接器使用 `https://worker.example.com`，查账用户打开 `https://ledger.example.com`。改用其他公网 HTTPS 端口时同步调整查账服务的 `--public-port`。[Nginx 路径匹配](https://nginx.org/en/docs/http/ngx_http_core_module.html#location) · [Nginx 代理指令](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_pass)

### 版本更新

首次启用时，由部署管理员在 Linux 安装 `cryptography`，保留一份独立的初始程序目录用于启动升级服务。业务账本、HTTPS 证书、连接器令牌、发布目录均放在程序版本目录外。继续用 SSH 转发访问回环工作台。公网只代理查账和连接器的相应路径。

在受信任的发布电脑生成 RSA 签名密钥，将公钥复制到服务器发布目录的 `public.pem`，以及首个支持在线更新的 Windows 客户端目录下的 `local/update-public.pem`。私钥留在发布电脑。旧版 Windows 客户端需先安装一次支持在线升级的版本，并沿用原本的 `local` 目录及外部队列文件。客户以后从最初安装的 `SixCountDesktop.exe` 启动，由它选择当前版本。

```sh
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out sixcount-release-private.pem
openssl pkey -in sixcount-release-private.pem -pubout -out public.pem
```

用原服务账号在独立目录准备 `release-service.json`。配置沿用现有域名、证书路径、服务端口、机器人及群编号。示例中的账本应当已经创建。

```json
{
  "baseline_version": "1.0.0",
  "db": "/srv/sixcount-data/sixcount.sqlite3",
  "cert": "/etc/sixcount/backend.pem",
  "key": "/etc/sixcount/backend-key.pem",
  "host": "ledger.example.com",
  "account": "configured-wechat-id",
  "chats": [1],
  "dashboard_port": 8765,
  "portal_port": 8766,
  "worker_port": 8770,
  "public_port": 443
}
```

停止原先单独运行的三个 SixCount 服务，由同一个进程接管。通过原服务的环境文件提供 `SIXCOUNT_WORKER_TOKEN`。如果采用 systemd，使用 `KillMode=control-group`，确保接管进程重启时三个子进程一起退出。发布目录只向 SixCount 服务账号开放写入权限。

```sh
python3 tools/release_service.py --root /srv/sixcount-releases --config /etc/sixcount/release-service.json
```

在发布电脑制作两个独立的包。服务器包包含项目服务代码和知识库。Windows 包以 `tools/build_windows_desktop.ps1 -Version 1.0.1` 加已有打包参数生成，用输出的 `SixCountConnector` 目录制作签名包。程序版本须和签名清单一致。签名工具需要 `cryptography`。

```text
python tools/online_release.py server 1.0.1 <源代码目录> <发布私钥文件> sixcount-server-1.0.1.zip
python tools/online_release.py windows 1.0.1 <Windows完整客户端目录> <发布私钥文件> sixcount-windows-1.0.1.zip
```

- 后台打开「版本更新」。上传并校验服务器包后点「更新服务器」，上传并校验 Windows 包后点「发布客户端新版」。两项独立生效。
- 服务器升级时暂停业务请求，停掉旧进程，校验备份，再启动新版的三个服务。新版启动或账本检查失败时恢复旧程序和升级前的账本。备份与每个服务的日志位于发布目录。更新期间 Windows 仍可把消息写入本机队列。服务器重启后如原会话失效，客户端重新登录原账号继续补传。
- Windows 客户在「设置 → 软件更新」点「检查更新」，看到版本后确认。客户端验证签名和包内容，等待适配器停止，再试启动新版。程序、连接器或适配器的启动检查失败时恢复之前的程序版本。升级全程使用原配置、队列与日志路径。由此保留的本机数据也继续支持前文的备份与恢复。

### 开奖管理

按地区和期号筛选，可查看最近一次采集时间、来源、失败原因和待核对号码。采集异常可重试，已保存结果可回看。手动录入先预览七球，页面单独标出六个平码和特码。取消会保留原账期与账单。重新采集后应核对最新一轮结果；已有开奖结果的账期可查看号码。

新澳默认读取两个第三方开奖历史页。使用完整七位期号，例如 `2026327`。仅当两个页面都列出该期、日期相同且七个号码一致时，系统生成待核对结果并记录来源。源不可用、同一期冲突或开奖尚未出现时，页面会显示失败并保留现有账单。

一键启动会每两分钟检查当前新澳与香港期号。若已填写开奖日期，则从当地开奖日期当天开始检查。自动采集成功后先进入「待核对」，管理员确认保存后才截止该期并结算。用 `--no-auto-draw` 可关闭自动检查。单独运行 `tools/serve.py` 时，通过 `--auto-draw` 开启。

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

独立 Windows 客户端按当前账号中的群 ID `wechat_id` 收发，连接配置中的 `name` 用于本机显示，可以省略。群聊改名或与其他群同名后，原群 ID 和服务器授权仍有效即可继续收发。找不到原 ID 时，可在「群设置」查看待核对的群。

在「连接配置」选择指定机器人账号的配置文件。工具栏显示 `account` 或可选的 `account_name`，鼠标悬停可查看实际账号标识和当前队列的绑定。更换机器人的微信号时，从「打开本机数据」选择该账号的队列文件，也可以输入新文件名。旧队列保留原账号的待传消息、日志和读取进度。

双击重开客户端时会恢复上次选择的连接配置和队列文件，启动适配器仍需点击按钮。带 `--state` 或 `--adapter-config` 的命令行启动可用于临时验收，本次选择只在当前窗口有效。

原生客户端登录后，可在「设置 → 测试连接」核对当前客户会话、机器人账号和群 ID。部署时搭配使用同一批交付的 Windows 客户端和服务器包。账号授权不符时消息继续保存在本机待上传队列，授权校正后自动补传。

电脑微信保持登录和联网即可后台收录。启动监听无需打开微信主窗。只收录时运行上面的命令。

首次启用会话时，以当前最新消息为起点。之后连接器把已处理的进度存在账本中，重启后继续读取微信本机仍保留的新消息。收到得太晚或账期已截止的流水进待核对。停用再启用会话时重新建立起点。

连接器运行时，Windows 右下角显示六叔统计机器人托盘图标。若图标被收起，点任务栏的「^」即可找到。绿色表示当前 Windows 用户的电脑微信在运行，且已绑定会话最近都能读库。黄色表示正在检查。红色表示电脑微信未运行、读库出错或有会话在 15 秒内没有成功轮询。鼠标悬停可看最近读库和新消息的时间，启用回复时也显示待发和待核对数量。绿色反映本机接收状态。停止连接器时图标消失。

一键启动时，只在开启「允许自动回执和群指令」的会话发送回执。单独运行连接器还须加 `--reply`。新消息成功入账时会保存待发回执，例如「#1收单 + 20」，其中 #1 是查单使用的单号，20 是该条消息的下注总额。报表、图片报表、总结和图片总结只接受已配置查询人的指令，并绑定原会话和期号。图片由发送回执的服务使用中文字体渲染。字体或渲染组件不可用时，机器人在原会话回复文字版。

已配置的查询人还可以发送 `帮助`、`总数`、`状态`、`查开奖`、`查单 #单号`，这些指令按原会话查询，发送结果保存在「运行与回执」。`查开奖` 显示已保存在账本的号码和来源。

管理员可从「会话名单 → 群指令」按群新增、修改或删除别名。例如把 `汇总` 映射到 `总数`，或把 `图1` 映射到 `图片报表`。原指令继续可用，别名只用于配置它的群，发送完整别名才触发。查单别名也支持 `别名 #123`。保存后下一条消息即使用新配置，已排队的回执沿用接收当时的指令。别名共用原指令的查询人或费率代理权限，以及该群的自动回执开关。

在会话名单的群聊编辑页填写「费率代理微信标识」，并开启群指令。代理在本群发 `设置费率`，复制机器人返回的整份费率单，修改数字并直接发回群里。例如 `特码=47/0.05` 表示默认 47 倍、水位 5%。特码默认选 46 或 47 倍，也可在单条消息中注明 `46倍` 或 `47倍`。省略该项水位则使用单上的默认水位。统一水位 `*` 表示保留各项设置，也可填写一个水位覆盖所有玩法。校验并保存后机器人回复 `已保存费率`。新入账使用本群费率，历史订单保留自己的参数。当模板已过时或来自其他群时，代理可以重新发 `设置费率` 获取当前模板。

新单和费率单使用用户确认的玩法表，赔率均含本金。其他旧玩法的记录仍可按原快照查询、结算和导出。

后台模式已在电脑微信 4.2.0.53 验证双账号收录与发送回执。双账号实测中，接收账号收起已登录主窗后，另一账号仍在原群收到状态回复。连接器同时核对已登录账号和微信核心指纹。SDK 待连接或版本不符时，回执留在待发队列。已经尝试发送且结果不明确时，账单标为「回执待核对」。每笔回执只自动提交一次。兼容其他工作方式时可加 `--foreground-replies`，打开对应的微信会话并留空输入框后发送。

后台回执使用 `wechatbot_api 0.1.0.dev19`。按该 SDK 的非商业许可在本机安装发行包中的对应 wheel。打包前装好 SDK，PyInstaller 会收集同一环境中的运行时。SDK 说明和适用范围参见 [wechatbot v0.13.1 SDK 文档](https://github.com/PorkLittleHamburger/wechatbot/tree/v0.13.1/vendor/wechatbot_api)。

```powershell
python -B -X utf8 tools/start_sixcount.py --background-replies
.\dist\SixCount\SixCount.exe
```

单独运行连接器时请使用 `--reply --background-replies`。托盘悬停另显示后台发送的连接状态。

### 合并转发、图片和语音

连接器收到含可展开内容的合并转发时，按项目拆开并保留原文、转发层级、来源显示名和时间。图片和语音先登记为待核对记录，可在该条记录上点击「补传附件」。也可在「待核对 → 导入聊天或附件」手动导入合并转发 XML、图片或音频。核对前不会入账，也不会生成收单回执。同一来源事件重复读取只登记一次。人工核对时沿用记录入队时的账期范围。

卡片中的嵌套转发缺少原文时，该位置显示「嵌套转发待核对」，同卡片其他可展开的原文仍进入待核对。可按位置在微信中打开原卡片补查。

遇到普通聊天、图片或语音，可以在待核对列表选「标为非订单」并填写原因。该条从待核对移出，原文和操作记录可在「查单 → 非订单」查看，也可恢复到原会话重新核对。

图片支持 PNG、JPG、BMP 和 WebP。Windows 使用系统简体中文 OCR，Linux 使用 Tesseract 简体中文 OCR。音频支持 WAV、MP3、M4A、OGG、OPUS、FLAC、AMR 和微信 SILK 语音。单个附件限 12 MB，音频最长 3 分钟。账本保存文件名、SHA-256 和识别文本，原件请自行保留。识别与文件转换在运行工作台的电脑或服务器处理。识别组件不可用时，恢复后可用「重试识别」重新上传同一个文件。已核对条目的原文、识别结果和人工修正内容可从「查单」查看。

在 Linux 上运行工作台时，安装 Pillow、Tesseract 和 `chi_sim` 简体中文语言数据。Ubuntu 可安装 `tesseract-ocr` 和 `tesseract-ocr-chi-sim`。Tesseract 通常从进程的可执行文件路径查找，也可通过 `SIXCOUNT_TESSERACT` 指定程序路径。[Tesseract 官方安装说明](https://tesseract-ocr.github.io/tessdoc/Installation)

语音识别使用 `vosk` 和 `imageio-ffmpeg`。Windows 工作台打包时还需 WinRT 依赖。语音模型使用 [Vosk 模型页](https://alphacephei.com/vosk/models) 的普通话轻量模型，解包至 EXE 同级的 `local/media-models/vosk-model-small-cn-0.22`。也可用环境变量 `SIXCOUNT_VOSK_MODEL` 指定模型目录。同样的路径规则适用于源码项目根目录。

在运行工作台的系统安装匹配平台的 SILK 解码器。源码版默认读取 `local/silk-codec` 下的 `silk.exe`（Windows）或 `silk`（Linux），也可用 `SIXCOUNT_SILK_CODEC` 指定解码器路径。Windows 打包会将已准备好的解码器和许可文件放入 `_internal/silk-codec`。工作台先在本机解码，再用 Vosk 转写。[Windows 发布文件](https://github.com/ljh-sh/silk/releases/tag/v0.3.1) · [已验证的 Linux x86-64 发布文件及校验值](https://github.com/ljh-sh/silk/releases/expanded_assets/v0.3.0)

### 备份及 Windows 打包

备份和恢复均生成一个新的账本文件，校验 SQLite 完整性。恢复后可通过 `--db` 打开新文件核对历史、待发回执和读取进度。
当前 `tools/sixcount.spec` 打包完整的本机开发系统，包含核心算法。正式 Windows 客户端使用独立的薄客户端发行流程。安装和验收边界见[项目交接](docs/07-项目交接.md#服务器与-windows-客户端)。

```powershell
python tools/ledger_backup.py backup local/sixcount.sqlite3 local/backup.sqlite3
python tools/ledger_backup.py restore local/backup.sqlite3 local/restored.sqlite3
python -m pip install pyinstaller
$env:SIXCOUNT_DEV_BUILD = '1'
python -m PyInstaller --workpath local/packaging-work tools/sixcount.spec
```

打包后运行 `dist/SixCount/SixCount.exe`。换电脑时先结束旧机收录，在旧机的 EXE 目录备份。使用自定义账本的情况下，将命令的第一个账本路径改为正在使用的路径。

```powershell
.\SixCount.exe backup .\local\sixcount.sqlite3 .\sixcount-verified.sqlite3
```

把 `SixCount.exe`、`_internal`、已安装的 `local/media-models` 和校验过的备份复制到新电脑的独立目录。在新目录恢复账本，然后打开本机工作台核对数据。

```powershell
.\SixCount.exe restore .\sixcount-verified.sqlite3 .\local\sixcount.sqlite3
.\SixCount.exe --dashboard-only --no-auto-draw
```

恢复会创建缺失的账本目录。如果新机已经生成同名账本，可把备份恢复到 `local/restored.sqlite3`，再给工作台和手机查账的启动命令都加上 `--db .\local\restored.sqlite3`。恢复结果包含群费率、订单、开奖、飞单、账号授权和读取游标。手机端需在新地址重新登录，HTTPS 证书由新地址的配置决定。确认账本和会话后，在新电脑安装兼容的电脑微信，用原微信号登录，再开启监听。换机后的消息补录范围取决于新电脑的微信历史同步结果，图片总结使用新电脑已安装的中文字体。

`restore` 会把备份中仍为「发送中」的回执标为「待核对」。原领取编号仍可补报同一次送达结果，其他待发回执可以继续处理。原账本和备份文件保留原状。

### 独立 Windows 客户端换机

先在旧机停止适配器。在 `SixCountConnector.exe` 同级目录运行以下命令。备份包含待传消息、群设置、读取进度和收发日志，使用复制前生成的校验清单验证文件。若使用自定义队列，替换命令里的队列路径。

如果服务器恢复了较早的账本并拒绝补报回执，Windows 客户端会保留本机结果，暂停该群的自动回执。消息继续收录和上传。点击状态栏「回执同步待核对」，在原群与工作台核对旧回执，然后选择「已核对，恢复回执」。

状态栏显示「回执结果待同步」时，客户端仍会尝试上传新消息，并在服务恢复后补报已保存的结果。可在「消息日志」查看新消息是否已被服务器接收。

```powershell
.\SixCountConnector.exe backup .\local\worker.sqlite3 .\SixCount-客户端备份
```

把完整备份目录带到新机，用新目录恢复，然后指定恢复后的队列打开桌面窗口。

```powershell
.\SixCountConnector.exe restore .\SixCount-客户端备份 .\local\从旧机恢复
.\SixCountDesktop.exe --state .\local\从旧机恢复\worker.sqlite3
```

在新机重新配置原微信账号、原服务器地址和设备凭证。服务器账本使用上节的备份命令单独处理。旧机保持停止，先核对新机的待传队列和日志，再启动适配器。新机开始收发前如需撤回本次迁移，可从旧机原队列恢复服务。后续消息读取取决于新机上同一微信账号的会话和历史同步状态。

恢复后，状态栏显示「微信适配器已停止」。适配器启动后会重新核对微信和群绑定。运行状态长期未收到更新时，状态栏显示「微信状态更新超时」。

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
