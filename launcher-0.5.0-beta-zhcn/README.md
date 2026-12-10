# HellForge 0.5.0-beta 简中启动器补丁

适用于 Windows 官方发行包内的 `0.5.0-beta`（`806685d8`）。汉化移植和补译以 [PR #1](https://github.com/Lew1sMason/hellforge-zh_cn-patch/pull/1) 为基础。补丁包含启动器、Steam 下载对话框和三项档案模板说明。

## 构建拖拽包

在仓库根目录运行：

```powershell
python -B work/build_launcher_0.5.0.py `
  --input-dir work/original-launcher-0.4.0-beta `
  --target-dir HellForge-0.5.0-beta-workspace/app/launcher
```

`--input-dir` 放原版 0.4 的两个 DLL。`--target-dir` 指向官方 0.5 的 `app/launcher`，其上一级应有 `app-build.json` 与 `profile-templates.json`。脚本校验原件并生成 `work/release-0.5.0-beta/HellForge-0.5.0-beta-zhcn-806685d8.zip`。如需更换输出目录，可在本仓库的 `work` 下指定 `--out`。

- `translation-diff.csv` 是应用人工裁定前的双 DLL 差异扫描，含旧、新调用位置和可复用译文。
- `reviewed-callpoints.csv` 记录已核对的迁移位置，绑定本版原件哈希。它补充扫描器的自动对齐。
- `extra-translations.csv` 是本版补译和改写文案。出现明确的本版译文与旧译冲突时，以本版补译为准，覆盖情况写入 `build-report.json`。
- `build-report.json` 记录实际补丁数量和仍待审的旧调用位置。未确认的候选保持原文。
- `installer/manifest.json` 记录允许的原版哈希。ZIP 中的 `manifest.json` 和 `install.bat` 一起生成，使用同一份原件和补丁哈希。

## 安装与卸载

解压整个 ZIP，关闭工作中的 HellForge 后，把包含 `app` 的 HellForge 根目录拖到 `install.bat`。看到 `Install OK.` 即完成。卸载时把同一个根目录拖到 `uninstall.bat`，看到 `Uninstall OK.` 表示已恢复。保留解压目录里的 `backup`，其中存放安装前的三份原件。

## 本地验证

用官方 Windows 0.5 的 `806685d8` 原件构建，读回核对 Launcher 的 3,884 处和 SteamDownload 的 394 处字符串调用。补丁保留 PR #1 的覆盖，另复用 20 处 Launcher 旧译。档案模板仅修改三个 `description`。

从 ZIP 解包，在独立目录验证安装、重复安装、卸载、重复卸载及 SHA-256。篡改输入包中的 JSON 后，安装在备份和覆盖前被拦截。运行中的 HellForge 与 F8 用户界面不在本轮验证范围内。

## 截图补译

补入版本切换、档案同步的固定界面提示、模组索引和星球卡片文案。`BackendMessage` 按英文原文移除后端前缀，这个匹配键必须保留。旧快照的错误正文来自共享程序集和后端，备份下拉项的旧说明来自已有记录，这两项仍需显示层处理。

[银河战争官方名称对照](galactic-war-official-names.csv) 以发布包内置星图为条目范围，对照游戏构建 `25480438` 的英文与简中字符串 ID。`matched` 为同名对照，`matched_alias` 为核对过的官方标题别名，`not_found` 保留英文。星球 `268`（Luxuriant）的官方名称是「富源」，字符串 ID 为 `a8f91202`。对照表暂未接入运行时渲染，现有补丁仅替换启动器的固定显示文案。

升级同一个 HF 版本的旧汉化时，先用旧补丁的 `uninstall.bat` 恢复三份原件，再用新版的 `install.bat`。两版分别保留各自的备份目录。
