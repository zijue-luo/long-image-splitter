"""
i18n.py — tiny translation layer for the GUI.

The whole UI is built through ``t(key, **kwargs)``. Two languages ship today
(Simplified Chinese and English); add another by extending each entry in
``STRINGS`` with a new language code. ``t`` formats with ``str.format`` only
when keyword arguments are supplied, so strings that contain literal braces
(e.g. the ``{stem}`` filename-template hint) pass through untouched.

This module holds no Tk objects, so it stays import-safe for headless code.
"""

from __future__ import annotations

import locale
from typing import Dict

# Supported language codes, in display order. The label is what the language
# picker shows for each (always written in that language itself).
LANGUAGES: Dict[str, str] = {
    "zh": "中文",
    "en": "English",
}

DEFAULT_LANGUAGE = "zh"

# key -> {lang_code: text}. Keys are stable identifiers; never display a key.
STRINGS: Dict[str, Dict[str, str]] = {
    # --- window ---
    "app.title": {"zh": "长图自动拆分", "en": "Long Image Splitter"},

    # --- Area A: presets ---
    "a.presets": {"zh": "参数预设", "en": "Parameter Presets"},
    "a.recommended": {"zh": "← 推荐", "en": "← recommended"},
    "preset.custom": {"zh": "自定义", "en": "Custom"},

    # --- Area A: fine tuning ---
    "a.fine_tuning": {"zh": "精细调参", "en": "Fine Tuning"},
    "a.recompute": {"zh": "↻ 使用参数重新计算当前图",
                    "en": "↻ Recompute current image"},
    "a.recompute_hint": {"zh": "（调参默认只影响下一张）",
                         "en": "(tuning applies to the next image by default)"},

    # --- knob labels (keyed by knob.key) ---
    "knob.cov_t": {"zh": "覆盖率阈值 (越高越严)",
                   "en": "Coverage threshold (higher = stricter)"},
    "knob.sharp_t": {"zh": "锐度阈值 (越高越严)",
                     "en": "Sharpness threshold (higher = stricter)"},
    "knob.straight_t": {"zh": "对齐度阈值 (越高越严)",
                        "en": "Alignment threshold (higher = stricter)"},
    "knob.grad_t": {"zh": "梯度强度 (越高越严)",
                    "en": "Gradient strength (higher = stricter)"},
    "knob.seg_rel": {"zh": "最小子图高度占比",
                     "en": "Min sub-image height ratio"},

    # --- Area A: save settings ---
    "a.save_settings": {"zh": "保存设置", "en": "Save Settings"},
    "a.name_format": {"zh": "文件名格式", "en": "Filename format"},
    "a.name_tokens": {"zh": "可用: {stem} {index} {label}",
                      "en": "Available: {stem} {index} {label}"},
    "a.name_example": {"zh": "示例：{name}.jpg", "en": "e.g. {name}.jpg"},
    "a.name_example_stem": {"zh": "示例", "en": "sample"},

    "a.output_location": {"zh": "输出位置", "en": "Output location"},
    "a.out_subfolder": {"zh": "源图旁的 <名称>_split 子文件夹",
                        "en": "<name>_split subfolder next to the source"},
    "a.out_same": {"zh": "与源图相同文件夹", "en": "Same folder as the source"},
    "a.out_custom": {"zh": "自定义:", "en": "Custom:"},
    "a.choose": {"zh": "选择…", "en": "Choose…"},

    "a.after_save": {"zh": "保存成功后对原始长图",
                     "en": "After a successful save, the original"},
    "a.after_nothing": {"zh": "不操作", "en": "Do nothing"},
    "a.after_delete": {"zh": "删除原始长图", "en": "Delete the original"},
    "a.after_move": {"zh": "移动到 {folder} 子文件夹",
                     "en": "Move to the {folder} subfolder"},
    "a.after_move_hint": {"zh": "（批量处理时自动跳过 {folder} 目录）",
                          "en": "(the {folder} directory is auto-skipped in batch)"},

    "a.force_lossless": {"zh": "强制无损（JPEG）", "en": "Force lossless (JPEG)"},
    "a.force_lossless_hint": {
        "zh": "（勾选：切点吸附到无损边界，零质量损失；"
              "不勾选：精确像素切割，极小重编码损失）",
        "en": "(checked: cuts snap to lossless boundaries, zero quality loss; "
              "unchecked: exact-pixel cut with minimal re-encode loss)"},

    "a.jpegtran_bundled": {"zh": "已内置 ✓", "en": "bundled ✓"},
    "a.jpegtran_missing": {"zh": "未找到，将重编码",
                           "en": "not found, will re-encode"},
    "a.jpegtran_state": {"zh": "JPEG 无损引擎 jpegtran：{state}",
                         "en": "JPEG lossless engine jpegtran: {state}"},
    "a.jpegtran_hint": {"zh": "（已自动内置，无需配置；如需使用其他版本可在下方指定）",
                        "en": "(bundled automatically; specify another build below "
                              "if you need one)"},

    # --- language picker ---
    "a.language": {"zh": "语言 / Language", "en": "Language / 语言"},

    # --- Area B: top bar ---
    "b.open_file": {"zh": "打开文件", "en": "Open File"},
    "b.open_folder": {"zh": "打开文件夹", "en": "Open Folder"},
    "b.add_line": {"zh": "新增线:", "en": "Add line:"},
    "b.orient_h": {"zh": "横", "en": "H"},
    "b.orient_v": {"zh": "竖", "en": "V"},

    # --- Area B: bottom bar ---
    "b.accept_save": {"zh": "接受并保存  ✓", "en": "Accept & Save  ✓"},
    "b.skip": {"zh": "跳过", "en": "Skip"},
    "b.select_all": {"zh": "全选", "en": "Select All"},
    "b.deselect_all": {"zh": "全不选", "en": "Deselect All"},
    "b.edit_hint": {
        "zh": "拖动线条移动 · 空白处点击新增 · 点 × 删除 · 点击线条后用方向键微调",
        "en": "Drag to move · click to add · × to delete · arrow keys to nudge"},

    # --- Area B: empty / welcome ---
    "b.empty_title": {"zh": "选择要处理的图片", "en": "Choose images to process"},
    "b.empty_hint": {
        "zh": "打开文件夹：递归处理其下所有图片，仅长图送入检视\n"
              "打开文件（可多选）：所选文件全部送入检视，无论是否长图",
        "en": "Open Folder: recurse through every image, only long ones go to review\n"
              "Open File (multi-select): every chosen file goes to review, long or not"},

    # --- Area B: status / loading ---
    "b.loading_next": {"zh": "正在加载下一张…", "en": "Loading next…"},
    "b.searching": {"zh": "正在查找…", "en": "Searching…"},
    "b.searching_next": {"zh": "正在查找下一张…", "en": "Searching for next…"},
    "b.kind_long": {"zh": "长图", "en": "Long image"},
    "b.kind_not_long": {"zh": "非长图", "en": "Not long"},
    "b.left_exact": {"zh": "还剩 {n} 张长图", "en": "{n} long images left"},
    "b.left_approx": {"zh": "还剩 ≥{n} 张（已扫描 {pct}%·共找到 {found} 张）",
                      "en": "≥{n} left (scanned {pct}%, {found} found)"},
    "b.counters": {"zh": "已保存 {saved} · 跳过 {skipped}",
                   "en": "saved {saved} · skipped {skipped}"},
    "b.status_searching": {"zh": "{label} {hint}  {counters}",
                           "en": "{label} {hint}  {counters}"},
    "b.status_item": {"zh": "{kind} · {w}×{h} · {hint}  {counters}",
                      "en": "{kind} · {w}×{h} · {hint}  {counters}"},

    # --- dialogs ---
    "dlg.choose_output": {"zh": "选择输出文件夹", "en": "Choose output folder"},
    "dlg.choose_jpegtran": {"zh": "选择 jpegtran 可执行文件",
                            "en": "Choose the jpegtran executable"},
    "dlg.choose_folder": {"zh": "选择文件夹（含子文件夹）",
                          "en": "Choose a folder (subfolders included)"},
    "dlg.choose_images": {"zh": "选择图片（可多选）",
                          "en": "Choose images (multi-select)"},
    "dlg.filter_images": {"zh": "图片", "en": "Images"},
    "dlg.filter_all": {"zh": "所有文件", "en": "All files"},

    "msg.no_images_title": {"zh": "无图片", "en": "No images"},
    "msg.no_images_body": {"zh": "该文件夹下没有支持的图片。",
                           "en": "No supported images in this folder."},
    "msg.unsupported_title": {"zh": "不支持", "en": "Unsupported"},
    "msg.unsupported_body": {"zh": "所选文件都不是支持的图片格式。",
                             "en": "None of the selected files are supported images."},
    "msg.no_lines_title": {"zh": "没有分割线", "en": "No split lines"},
    "msg.no_lines_body": {"zh": "当前没有任何分割线，确定跳过保存？",
                          "en": "There are no split lines. Skip saving?"},
    "msg.save_failed_title": {"zh": "保存失败", "en": "Save failed"},
    "msg.save_failed_body": {"zh": "{name}:\n{exc}", "en": "{name}:\n{exc}"},
    "msg.kept_title": {"zh": "未处理原图", "en": "Original kept"},
    "msg.kept_body": {"zh": "切片校验未通过，已保留原始长图以策安全。",
                      "en": "Slice verification failed; the original was kept for safety."},
    "msg.delete_failed_title": {"zh": "删除失败", "en": "Delete failed"},
    "msg.delete_failed_body": {"zh": "原图未删除：{exc}",
                               "en": "Original not deleted: {exc}"},
    "msg.move_failed_title": {"zh": "移动失败", "en": "Move failed"},
    "msg.move_failed_body": {"zh": "原图未移动：{exc}",
                             "en": "Original not moved: {exc}"},
    "msg.done_title": {"zh": "完成", "en": "Done"},
    "msg.done_body": {"zh": "处理完毕。\n已保存 {saved} 张，跳过 {skipped} 张。",
                      "en": "Processing complete.\nSaved {saved}, skipped {skipped}."},
}

_current = DEFAULT_LANGUAGE


def system_default() -> str:
    """Best-effort guess of the user's language from the OS locale."""
    try:
        code, _ = locale.getdefaultlocale()
    except (ValueError, OSError):
        code = None
    if code and code.lower().startswith("zh"):
        return "zh"
    return "en" if code else DEFAULT_LANGUAGE


def normalize(lang: str) -> str:
    """Return *lang* if supported, else the default."""
    return lang if lang in LANGUAGES else DEFAULT_LANGUAGE


def set_language(lang: str) -> None:
    global _current
    _current = normalize(lang)


def get_language() -> str:
    return _current


def t(key: str, **kwargs) -> str:
    """Translate *key* into the current language.

    Falls back to the default language, then to the key itself, so a missing
    entry degrades visibly instead of raising. ``str.format`` runs only when
    keyword arguments are passed, leaving literal-brace strings intact.
    """
    entry = STRINGS.get(key)
    if entry is None:
        return key
    text = entry.get(_current) or entry.get(DEFAULT_LANGUAGE) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError):
            return text
    return text
