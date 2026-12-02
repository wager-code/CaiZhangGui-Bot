<div align="center">

# 彩掌柜机器人

**CaiZhangGui-Bot**

在 Windows 上收录授权群聊消息、核对记录和查看报表。客户可在网页查询授权群的账单。

[功能一览](#功能一览) · [快速体验](#快速体验) · [使用文档](#使用文档)

</div>

## 功能一览

| 功能 | 可以做什么 |
| --- | --- |
| 群消息与回执 | 收录已授权的群消息，查看待补传和收发记录，按设置发送回执。 |
| 人工核对 | 保留原文，将需要确认的记录集中起来逐条核对。 |
| 统计与报表 | 按群和账期查看明细与汇总，生成图片报表用于对账。 |
| 网页查账 | 从手机或电脑查看授权群的账单，支持单群查询和多群汇总。 |

## 快速体验

Windows 便携版 0.92.6 解压后运行 `SixCountCppPreview.exe`，使用后台已开通机器人授权的账号和密码登录。设备和群采集在登录后按授权配置。见 [Windows 客户端接入](desktop/SixCount.CppPreview/新部署接入.md)。

本机演示工作台使用独立演示账本。用 Python 3.12 在终端运行以下命令。

```powershell
git clone https://github.com/wager-code/CaiZhangGui-Bot.git
cd CaiZhangGui-Bot
python -B -X utf8 tools/serve.py --demo
```

打开终端显示的地址，默认是 [本机演示工作台](http://127.0.0.1:8765)。

## 使用文档

- [使用与维护指南](docs/08-使用与维护.md)
- [本机开发与部署](docs/09-本机开发与部署.md)
- [项目交接](docs/07-项目交接.md)
- [Windows 客户端功能与验收](desktop/SixCount.CppPreview/客户端功能与验收.md)
