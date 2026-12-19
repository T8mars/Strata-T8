# Strata 上游文档

本目录是 **Strata-T8 Windows 整合包**。安装、模型导入和自动更新请看 [T8 使用说明](README-PORTABLE.zh-CN.md)。整合包使用自带的 Python 和启动器，不需要另装上游桌面版。

- [与本次发行对应的 Strata v0.2.31 说明](https://github.com/Niko1221/Strata/blob/v0.2.31/README.md)
- [上游版本记录与下载](https://github.com/Niko1221/Strata/releases/tag/v0.2.31)
- [上游项目与贡献者](https://github.com/Niko1221/Strata)

上游的桌面安装包、目录结构和组件版本与 T8 不同。完整上游开发快照随源码保留在 `vendor/strata/` 中，不作为本整合包的安装指引。

## How does it work?

Strata 在本机运行模型，通过本地服务提供聊天和 API。详见[引擎与内存管理](docs/DETAILS.md)。

## Upstream documentation

Use the [T8 guide](README.md) for this Windows distribution. The [upstream README](https://github.com/Niko1221/Strata/blob/v0.2.31/README.md) describes the original Strata installer, app and terminal. Thanks to Niko1221 and all Strata contributors.

### Upstream only — not the T8 updater

本仓库保留的桌面版文档对应 `Strata-0.2.13-windows-x64-setup.exe`，不是 T8 整合包。T8 使用的上游源码快照为 [v0.2.31](https://github.com/Niko1221/Strata/releases/tag/v0.2.31)。
Only for an independent installation of the upstream **Terminal**, the upstream latest-release commands are:

```sh
curl -fsSL --connect-timeout 15 --max-time 120 https://github.com/Niko1221/Strata/releases/latest/download/install.sh -o install.sh && sh install.sh
```

```powershell
irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex
```
