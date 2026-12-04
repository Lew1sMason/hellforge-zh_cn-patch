# launcher-0.5.0-beta-zhcn

0.5.0-beta（806685d）的简中汉化。译文还是 0.4.0 那份主表，按调用点对齐移植过来，另外补了 0.5.0 新加的界面。

## 0.4.0 的包装不上

`install.bat` 里三个文件的 SHA-256 是写死的，0.4.0 的值。0.5.0 换了启动器，三个全对不上，脚本在 `:check` 就停了：

```
File missing, unreadable, or SHA-256 mismatch: "...\app\launcher\HellForge.Launcher.dll"
```

跟拖拽方式无关，是版本对不上。

## 文件

| 路径 | 用途 |
|---|---|
| `installer/manifest.json` | 0.5.0-beta 三个文件的原版与汉化后哈希 |
| `installer/batch/install.bat` | 拖拽安装，替换前逐个校验 |
| `installer/batch/uninstall.bat` | 拖拽卸载，从 `backup\` 恢复 |
| `extra-translations.csv` | 0.5.0 新增或改写文案的译文，`original,translation,methods,note` |
| `../work/build_launcher_0.5.0.py` | 从 0.4.0 原件加主表重建 0.5.0 的两个 DLL |

## 造一次

```
python work/build_launcher_0.5.0.py \
  --input-dir  path\to\HellForge-0.4.0\backup\app\launcher \
  --target-dir path\to\HellForge\app\launcher
```

`--input-dir` 放没改过的 0.4.0 两个 DLL，`--target-dir` 放**没改过**的 0.5.0 两个 DLL。读它们，写 `build\0.5.0\`，目标目录一个字节都不动。

跑完先看 `build\0.5.0\build-report.json`：

- `launcher_callpoints` / `steam_callpoints`：落位数量
- `unresolved` 里 `text-absent` 是 0.4.0 有、0.5.0 删掉的文案，可以放着
- `unresolved` 里 `ambiguous:N` 是同一句在 N 处引用，得人来定，改 `extra-translations.csv` 的 `methods` 字段限定位置

脚本自己会把全部 `ldstr` 读回来比一遍文本，对不上直接抛错，不会写出半成品。

## 装

1. 关掉 HellForge。
2. HellForge 安装目录拖到 `install.bat`。
3. `Install OK.` 就完事。卸装拖 `uninstall.bat`。

`backup\` 里是安装目录的原件，别删。

## 覆盖到哪

启动器 808 个调用点，Steam 下载对话框 11 个，档案模板说明 2 条。3881 条 `ldstr` 全量比对通过。

实机翻过六页：01 开始游戏、02 档案、03 模组、04 银河战争、05 控制台、06 设置。

## 还留英文的地方

- 内置模组的名字和描述（HellForge Editor、Hell Forge Difficulty、Vanilla Plus），走模组清单。
- 语言包列表里的语言名，走数据。
- 0.5.0 删掉或改写的 25 条旧译文，位置空着。
- `设置 > 检查并修复`、启动器自我更新会用原版盖掉这两个 DLL，得重装。

## 启动器再更新

`--target-dir` 指到新版本，`--out` 换个目录，重跑，再逐页对一遍。`pe_meta.py` 不用改。译文表沿用，新增文案进 `extra-translations.csv`。
