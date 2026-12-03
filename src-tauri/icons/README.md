# Tauri 图标来源说明

本目录图标全部由仓库内已有品牌素材生成，未引入外部图片、无需联网。

| 文件 | 尺寸 | 来源 / 生成方式 |
| --- | --- | --- |
| `32x32.png` | 32×32 | `ui/public/logo-512.png` 用 LANCZOS 缩放 |
| `128x128.png` | 128×128 | 同上 |
| `128x128@2x.png` | 256×256 | 同上（128 的 2 倍图） |
| `icon.png` | 512×512 | 同上（Tauri 通用图标，直接用原图） |
| `icon.ico` | 16/32/48/256 多尺寸 | 由 `ui/public/favicon.ico`（256×256）转换 |

生成时使用项目已有的 `.venv/Scripts/python.exe` + PIL（已安装）：

```bash
.venv/Scripts/python.exe -c "from PIL import Image; from pathlib import Path; \
s=Image.open('ui/public/logo-512.png').convert('RGBA'); o=Path('src-tauri/icons'); \
[s.resize((n,n),Image.LANCZOS).save(o/f) for n,f in \
 [(32,'32x32.png'),(128,'128x128.png'),(256,'128x128@2x.png'),(512,'icon.png')]]; \
Image.open('ui/public/favicon.ico').save(o/'icon.ico', sizes=[(16,16),(32,32),(48,48),(256,256)])"
```

`scripts/validate_desktop.py` 会逐个打开这些图片并校验尺寸。

## 关于随包引擎资源（bundle.resources 的取值说明）

`tauri.conf.json` 中 `bundle.resources` 选用的是 **`resources/engine/*`** 方案（而不是
直接写 `../dist/engine/*`），原因与流程如下：

1. `scripts/build_desktop.ps1` 先执行 `pyinstaller engine.spec`，产物落在 `dist/engine/`；
2. 再把 `dist/engine/*` 整体复制到 `src-tauri/resources/engine/`；
3. Tauri 打包时通过 `bundle.resources = ["resources/engine/*"]` 把这些文件收进安装包资源目录；
4. `src/main.rs` 会在 `resource_dir()/engine/engine.exe` 等几个候选路径中查找引擎可执行文件。

这样做的好处是 Tauri 侧只依赖 `src-tauri/` 内部的路径，不引用构建临时目录；
若改用 `"../dist/engine/*"` 方案，需同步修改 `main.rs` 的候选路径与复制步骤。
