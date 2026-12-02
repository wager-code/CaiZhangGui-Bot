# 6syun 服务端

安装包包含六叔统计机器人与财掌柜的服务端、一个本机运维入口和一套共享知识库。两个产品使用原来的客户端协议、系统服务、账本、账号和更新通道。六叔的内置识别规则和财掌柜的发布知识库继续各自运行。正式数据与签名私钥应保存在各自服务的备份位置。

建议将本目录迁到私有 GitHub 仓库 `wager-code/6syun-server`。构建需要两个产品的固定源码版本。客户端继续按产品发布。组合包不打包客户端、客户数据、生产配置或签名私钥。

## 构建与部署

在有两个源码目录和 Python 3.12 的电脑运行。若启用财掌柜在线更新，可传入相应的 `--finance-client-public` 和 `--finance-server-public` 公钥。

```powershell
python -B -X utf8 server-suite/build.py --sixcount . --finance E:/财掌柜 --output 6syun-server.tar.gz
```

解压到新装的 Ubuntu 24.04，复制 `sixcount/tools/deploy.ubuntu.example.json` 为 `sixcount.json` 并填写域名、机器人、群 ID 及六叔发布公钥。首次安装财掌柜时按提示设置管理员密码。

```bash
sudo bash suite/install.sh sixcount.json czg.6syun.com
```

用宝塔建三个 HTTPS 站点。六叔查账和机器人接口分别使用安装程序生成的六叔代理文件。财掌柜的站点使用 `/etc/6syun/finance-nginx.conf`。正式发布前用两套实际客户端分别验证登录。已有独立安装需要先核对备份和原域名，首次安装脚本会拒绝接管。

管理网页只监听回环地址。通过 SSH 转发后打开 `http://127.0.0.1:50892/`，页面会显示当前共享版本并链接到两个产品后台。

```bash
ssh -N -L 50892:127.0.0.1:50892 -L 50891:127.0.0.1:50891 -L 8765:127.0.0.1:8765 operator@example.com
sudo python3 -B /opt/6syun/suite.py status
```

## 共享知识库

维护一份完整案例清单。每条写明合成或已脱敏来源，并在原文和规范文本写明相同地区。发布前检查两套规则和财掌柜原有条目。案例有冲突时会报条目序号和原因。修改并重新预检后再发布。已有账单按原始入账保存的信息查询。

```bash
sudo python3 -B /opt/6syun/suite.py preview knowledge.json
sudo python3 -B /opt/6syun/suite.py publish knowledge.json --expect 0
```

`--expect` 填预检时的版本，防止并发覆盖。财掌柜用自身知识库接口向原客户端分发。六叔在现有解析遇到普通识别错误时，精确匹配已批准原文，并用当前会话规则复算地区、玩法、对象、金额、重复项及显式赔率。需要人工复核的原文会继续进入待核对。发布过程若中断，可运行 `resume` 重试同一次发布。回滚会以新版本重新发布旧案例清单，`0` 为空清单。

```bash
sudo python3 -B /opt/6syun/suite.py resume
sudo python3 -B /opt/6syun/suite.py rollback 0 --expect 1
```

知识库备份包括 `/var/lib/6syun/knowledge` 和两个产品各自的账本备份。恢复产品备份后，先核对共享版本，再继续发布。已有的本地条目可继续在各产品后台维护。已经进入共享库的案例应在共享清单修改。
