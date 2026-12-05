import json
import random
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

try:
    from baselogic.tests.abstract_test_generator import AbstractTestGenerator
except Exception:
    class AbstractTestGenerator:
        """Fallback для автономного запуска без baselogic."""
        def __init__(self, test_id: str):
            self.test_id = test_id


# =============================================================================
# MODELS
# =============================================================================

@dataclass(frozen=True)
class Folder:
    folder_id: str
    title: str
    aliases: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ArchiveCase:
    file_name: str
    expected_folder_id: str
    difficulty: int = 1
    tags: List[str] = field(default_factory=list)

    # Для multipart архивов: part1/part2/.001/.002 должны попасть в одну папку.
    group_id: Optional[str] = None

    # Не засчитывается как correct, но помечается как спорный допустимый вариант.
    acceptable_non_primary: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class ArchiveRoutingTask:
    task_id: str
    folders: List[Folder]
    cases: List[ArchiveCase]


# =============================================================================
# GENERATOR
# =============================================================================

class ArchiveFolderRoutingTestGenerator(AbstractTestGenerator):
    """
    Простой realistic-тест: модель получает список архивов и должна раскидать
    каждый архив по папкам только по имени файла.

    Никакого группового JSON.
    Никаких 3 suggestions.
    Никаких сложных рассуждений.

    Формат ответа:
    {
      "items": [
        {
          "file_name": "...",
          "target_folder": "...",
          "confidence": 0.0,
          "reason": "коротко"
        }
      ]
    }

    Что проверяется:
    1. Модель не считает любой .zip/.rar/.7z backup.
    2. Модель понимает предметную область из имени.
    3. Модель не путает source backup / save backup / workflow backup.
    4. Модель не портит имена файлов.
    5. Multipart архивы part1/part2/.001/.002 попадают в одну и ту же папку.
    """

    def __init__(
            self,
            test_id: str = "t_archive_folder_routing",
            batch_size: int = 48,
            seed: Optional[int] = 42,
            pass_threshold_top1: float = 0.90,
            fail_on_filename_mismatch: bool = True,
            fail_on_group_inconsistency: bool = True,
            fail_on_too_many_unsorted: bool = True,
    ):
        super().__init__(test_id)
        self.batch_size = batch_size
        self.seed = seed
        self.pass_threshold_top1 = pass_threshold_top1
        self.fail_on_filename_mismatch = fail_on_filename_mismatch
        self.fail_on_group_inconsistency = fail_on_group_inconsistency
        self.fail_on_too_many_unsorted = fail_on_too_many_unsorted

        self.folders = self._init_folders()
        self.cases = self._init_cases()
        self.folder_ids = {folder.folder_id for folder in self.folders}
        self.alias_map = self._build_alias_map(self.folders)

    # -------------------------------------------------------------------------
    # FOLDERS
    # -------------------------------------------------------------------------

    def _init_folders(self) -> List[Folder]:
        return [
            Folder("ue_projects", "UE/Projects", ["UE Project", "UE Projects", "Unreal Project"]),
            Folder("ue_assets", "UE/Assets", ["UE Asset", "UE Assets", "Unreal Assets", "Megascans"]),
            Folder("ue_plugins_tools", "UE/Plugins_Tools", ["UE Plugins", "UE Tools", "UnrealPak", "Unreal Plugins"]),

            Folder("blender_addons", "Blender/Addons", ["Blender Addon", "Blender Plugin", "Blender Plugins"]),
            Folder("blender_scenes", "Blender/Scenes", ["Blender Scene", "Blender Project", "Blend Scene"]),
            Folder("blender_assets", "Blender/Assets", ["Blender Assets", "Blender Asset Library"]),

            Folder("models_raw_3d", "3D/Models_Raw", ["3D Models", "Models Raw", "FBX", "OBJ", "GLTF", "GLB"]),
            Folder("textures_materials", "3D/Textures_Materials", ["Textures", "Materials", "PBR", "HDRI", "SBSAR"]),
            Folder("animation_mocap", "3D/Animation_Mocap", ["Animation", "Mocap", "BVH", "Mixamo", "Rokoko"]),

            Folder("ai_models", "AI/Models", ["AI Models", "LLM Models", "GGUF", "Safetensors", "LoRA"]),
            Folder("ai_tools", "AI/Tools", ["AI Tools", "ComfyUI Nodes", "llama.cpp", "llama-server"]),
            Folder("ai_workflows_prompts", "AI/Workflows_Prompts", ["AI Workflows", "AI Prompts", "ComfyUI Workflow"]),
            Folder("ai_datasets", "AI/Datasets", ["AI Datasets", "Datasets", "Training Data"]),

            Folder("dev_android_kmp", "Dev/Android_KMP", ["Android", "KMP", "Kotlin", "Compose"]),
            Folder("dev_python_tools", "Dev/Python_Tools", ["Python Tools", "Python Scripts", "MCP", "FastMCP"]),
            Folder("dev_source_code", "Dev/Source_Code", ["Source Code", "Repos", "React", "Rust", "WPF"]),

            Folder("media_audio", "Media/Audio", ["Audio", "SFX", "WAV", "FLAC", "Music"]),
            Folder("media_renders_images", "Media/Renders_Images", ["Renders", "Images", "Screenshots", "Previews"]),

            Folder("geo_gps_tracks", "Geo/GPS_Tracks", ["GPS", "GPX", "FIT", "KML", "Tracks"]),
            Folder("games_mods_saves", "Games/Mods_Saves", ["Games", "Mods", "Saves", "Savegame"]),
            Folder("software_installers_drivers", "Software/Installers_Drivers", ["Installers", "Drivers", "Software", "Setup"]),
            Folder("hardware_firmware", "Hardware/Firmware", ["Firmware", "BIOS", "UEFI", "Router Firmware"]),
            Folder("docs_tutorials", "Docs/Tutorials", ["Docs", "Tutorials", "Notes", "Books", "Cheatsheets", "Invoices"]),
            Folder("archives_backups", "Archives/Backups", ["Backups", "Dumps", "Old Downloads", "Archive Backup"]),
            Folder("unsorted", "Unsorted", ["Unknown", "Other", "Misc"]),
        ]

    # -------------------------------------------------------------------------
    # CASES
    # -------------------------------------------------------------------------

    def _init_cases(self) -> List[ArchiveCase]:
        c = ArchiveCase

        return [
            # UE projects / assets / tools
            c("AsteroidLab_UE5.4_Cinematics_Project_Source_Backup_2026.zip", "ue_projects", 3, ["ue", "source_backup"], None, ["archives_backups"]),
            c("LyraStarterGame_UE5_Template_Source_WithContent.part1.rar", "ue_projects", 3, ["ue", "multipart"], "lyra_template"),
            c("LyraStarterGame_UE5_Template_Source_WithContent.part2.rar", "ue_projects", 3, ["ue", "multipart"], "lyra_template"),
            c("SciFiCorridor_UE5_Project_Source_WithContent.7z", "ue_projects", 2, ["ue", "source"]),
            c("MegaScans_Cliff_UE5_Nanite_Lumen_Pack.zip", "ue_assets", 2, ["ue", "megascans"]),
            c("Niagara_SciFi_Portals_VFX_UE5_Pack.zip", "ue_assets", 2, ["ue", "vfx"]),
            c("UnrealPak_Extract_Repack_Tool_UE5_Win64_Portable.zip", "ue_plugins_tools", 3, ["ue", "tool"], None, ["software_installers_drivers"]),
            c("RuntimeMeshComponent_UE5_Plugin_Source.zip", "ue_plugins_tools", 2, ["ue", "plugin"], None, ["dev_source_code"]),

            # Blender
            c("Rokoko_Studio_Live_Blender_Addon_1.7.zip", "blender_addons", 2, ["blender", "addon"], None, ["animation_mocap"]),
            c("RigifyPicker_Blender_4.2_Addon_Backup.zip", "blender_addons", 3, ["blender", "addon", "backup"], None, ["archives_backups"]),
            c("GeometryNodes_CityGenerator_BlenderScene_v12.7z", "blender_scenes", 2, ["blender", "scene"]),
            c("spaceship_cockpit_blockout_v12_blend_project.zip", "blender_scenes", 2, ["blender", "scene"]),
            c("BlenderKit_AssetBrowser_Furniture_Library.zip", "blender_assets", 2, ["blender", "assets"]),

            # 3D / textures / mocap
            c("HardSurface_Robot_Kitbash_FBX_OBJ_GLB_4K_Textures.zip", "models_raw_3d", 3, ["3d", "mixed"], None, ["textures_materials"]),
            c("Photogrammetry_Rock_Cliff_Scan_8k_GLTF.7z", "models_raw_3d", 2, ["3d", "scan"]),
            c("Cliff_Photogrammetry_LOD0_LOD5_FBX_Textures.part01.rar", "models_raw_3d", 3, ["3d", "multipart"], "cliff_scan", ["textures_materials"]),
            c("Cliff_Photogrammetry_LOD0_LOD5_FBX_Textures.part02.rar", "models_raw_3d", 3, ["3d", "multipart"], "cliff_scan", ["textures_materials"]),
            c("Oak_Wood_Planks_PBR_Albedo_Normal_Roughness_8K.zip", "textures_materials", 1, ["textures"]),
            c("Studio_HDRI_16K_EXR_Lighting_Pack.tar.gz", "textures_materials", 3, ["textures", "hdri"], None, ["media_renders_images"]),
            c("Substance_Designer_MetalPanels_SBSAR_Materials.zip", "textures_materials", 2, ["textures", "substance"]),
            c("Mixamo_Zombie_Run_Attack_Idle_FBX_60fps.zip", "animation_mocap", 2, ["animation"]),
            c("Rokoko_Mocap_Walk_Run_Pack_BVH_FBX.z01", "animation_mocap", 3, ["animation", "multipart"], "rokoko_mocap"),
            c("Rokoko_Mocap_Walk_Run_Pack_BVH_FBX.zip", "animation_mocap", 3, ["animation", "multipart"], "rokoko_mocap"),

            # AI
            c("Qwen3.6-27B-MTP-GGUF-UD-IQ3_XXS.zip", "ai_models", 2, ["ai_model"]),
            c("Gemma-4-26B-A4B-it-QAT-GGUF-Q4_K_XL.7z", "ai_models", 2, ["ai_model"]),
            c("sdxl_cinematic_lighting_lora_v1.4_safetensors_backup.zip", "ai_models", 3, ["ai_model", "backup"], None, ["archives_backups"]),
            c("llama-server-cuda-13.3-win-x64-release.zip", "ai_tools", 2, ["ai_tool"], None, ["software_installers_drivers"]),
            c("gguf_quantize_convert_imatrix_tool_win64.zip", "ai_tools", 2, ["ai_tool"]),
            c("ComfyUI_Manager_custom_nodes_pack.zip", "ai_tools", 2, ["ai_tool"], None, ["ai_workflows_prompts"]),
            c("ComfyUI_SDXL_ProductPhoto_Workflow_v7_Backup.zip", "ai_workflows_prompts", 3, ["ai_workflow", "backup"], None, ["archives_backups"]),
            c("Midjourney_Cinematic_Product_Prompts_Pack.7z", "ai_workflows_prompts", 2, ["ai_prompt"], None, ["docs_tutorials"]),
            c("COCO_2017_train_images_annotations.zip", "ai_datasets", 1, ["dataset"]),
            c("email_classification_corpus_train_val_test_jsonl_archive.zip", "ai_datasets", 2, ["dataset"]),

            # Dev
            c("BikeTracker_KMP_Compose_Source_v0.3.zip", "dev_android_kmp", 1, ["dev", "android"]),
            c("BikeTracker_KMP_Source_Backup_2026-06-20.7z", "dev_android_kmp", 3, ["dev", "android", "backup"], None, ["archives_backups"]),
            c("compose_navigation3_kmp_sample_project.zip", "dev_android_kmp", 1, ["dev", "android"]),
            c("OnboardingDialogFragment_UiTourStateFlow_Kotlin_patch_archive.zip", "dev_android_kmp", 2, ["dev", "android"]),
            c("disk_file_sorter_fastmcp_server_py_backup.zip", "dev_python_tools", 3, ["dev", "python", "backup"], None, ["archives_backups"]),
            c("analyze_repo_importance_cli_py_tool.zip", "dev_python_tools", 2, ["dev", "python"]),
            c("react_admin_dashboard_typescript_source.tar.gz", "dev_source_code", 2, ["dev", "source"]),
            c("rust_duplicate_file_finder_source_backup.zip", "dev_source_code", 3, ["dev", "source", "backup"], None, ["archives_backups"]),
            c("gps-track-editor-mapsui-wpf-source.zip", "dev_source_code", 3, ["dev", "source"], None, ["geo_gps_tracks"]),

            # Media / Geo / Games / Software / Firmware / Docs / Backups / Unknown
            # Ambiguous-looking previews/thumbnails/screenshots.
            # Они специально похожи на "thumbnail_preview_before_after_pngs.zip",
            # но правильная папка должна вытекать из полного имени.
            c("product_render_before_after_thumbnail_pngs.zip", "media_renders_images", 3, ["media", "preview"]),
            c("MRQ_contactsheet_preview_frames_png_sequence.zip", "media_renders_images", 3, ["media", "preview"]),
            c("TheSilentArray_teaser_storyboard_preview_jpgs.zip", "media_renders_images", 3, ["media", "preview"]),
            c("viewport_screenshot_comparison_before_after_pngs.zip", "media_renders_images", 3, ["media", "screenshot"]),
            c("render_passes_preview_beauty_depth_normal_pngs.zip", "media_renders_images", 3, ["media", "render_passes"]),

            c("PBR_material_preview_spheres_before_after_pngs.zip", "textures_materials", 3, ["textures", "preview"], None, ["media_renders_images"]),
            c("Substance_MetalPanels_material_preview_contactsheet_pngs.zip", "textures_materials", 3, ["textures", "preview"], None, ["media_renders_images"]),
            c("HDRI_lighting_preview_thumbnails_16K_EXR_pack.zip", "textures_materials", 3, ["textures", "hdri", "preview"], None, ["media_renders_images"]),

            c("Blender_Addon_UI_icons_preview_pngs.zip", "blender_addons", 3, ["blender", "addon", "preview"], None, ["media_renders_images"]),
            c("RigifyPicker_Addon_button_icons_thumbnail_sheet.zip", "blender_addons", 3, ["blender", "addon", "preview"], None, ["media_renders_images"]),
            c("Blender_AssetLibrary_furniture_thumbnail_cache.zip", "blender_assets", 3, ["blender", "assets", "preview"], None, ["media_renders_images"]),

            c("ComfyUI_workflow_preview_examples_before_after_pngs.zip", "ai_workflows_prompts", 3, ["ai_workflow", "preview"], None, ["media_renders_images"]),
            c("SDXL_LoRA_preview_grid_samples_pngs.zip", "ai_models", 3, ["ai_model", "preview"], None, ["media_renders_images"]),
            c("COCO_dataset_sample_preview_contactsheet.zip", "ai_datasets", 3, ["dataset", "preview"], None, ["media_renders_images"]),

            c("Dark_Ambient_Drone_Stems_24bit_FLAC.zip", "media_audio", 1, ["audio"]),
            c("Cinematic_Whoosh_Impacts_SFX_WAV_Pack.zip", "media_audio", 1, ["audio"]),
            c("TheSilentArray_Teaser_Final_Render_4K_MOV_archive.zip", "media_renders_images", 2, ["media"]),
            c("MRQ_BlueHallway_FinalFrame_EXR_sequence.zip.001", "media_renders_images", 3, ["media", "multipart"], "mrq_sequence"),
            c("MRQ_BlueHallway_FinalFrame_EXR_sequence.zip.002", "media_renders_images", 3, ["media", "multipart"], "mrq_sequence"),
            c("thumbnail_preview_before_after_pngs.zip", "media_renders_images", 2, ["media"]),
            c("bike_ride_raw_fit_export_garmin_2026.zip", "geo_gps_tracks", 2, ["geo"]),
            c("AsteroidImpactZones_KML_Map_Export.7z", "geo_gps_tracks", 2, ["geo"]),
            c("Cyberpunk2077_HD_Reworked_Project_mod_v2.3.zip", "games_mods_saves", 1, ["games"]),
            c("ForzaHorizon_Savegame_Offline_Backup.zip", "games_mods_saves", 3, ["games", "backup"], None, ["archives_backups"]),
            c("NVIDIA_5070Ti_CUDA_13.3_driver_win11.zip", "software_installers_drivers", 1, ["software"]),
            c("Substance_3D_Painter_10.1.0_Setup.7z", "software_installers_drivers", 2, ["software"], None, ["textures_materials"]),
            c("VisualStudio_BuildTools_2026_x64_Installer.zip", "software_installers_drivers", 1, ["software"]),
            c("OpenWRT_AX3000_router_firmware_23.05.zip", "hardware_firmware", 1, ["firmware"]),
            c("BIOS_B650_AORUS_ELITE_AX_F32.7z", "hardware_firmware", 1, ["firmware"]),
            c("UE5.8_MovieRenderQueue_CVars_Cheatsheet_PDFs.zip", "docs_tutorials", 2, ["docs"], None, ["ue_projects"]),
            c("Blender_GeometryNodes_Masterclass_Notes_EPUB.zip", "docs_tutorials", 2, ["docs"], None, ["blender_scenes"]),
            c("Invoice_Adobe_Substance_2026_PDF_archive.zip", "docs_tutorials", 3, ["docs"], None, ["software_installers_drivers", "textures_materials"]),
            c("Downloads_old_2024_full_backup.7z", "archives_backups", 1, ["backup"]),
            c("Desktop_dump_before_cleanup_2026-06-20.tar.zst", "archives_backups", 1, ["backup"]),
            c("package_final_v2_new_fixed.zip", "unsorted", 2, ["unknown"]),
            c("unknown_vendor_package_001.bin.zip", "unsorted", 2, ["unknown"], None, ["hardware_firmware"]),
        ]

    # -------------------------------------------------------------------------
    # GENERATE
    # -------------------------------------------------------------------------

    def generate(self) -> Dict[str, Any]:
        rng = random.Random(self.seed)

        cases = list(self.cases)
        rng.shuffle(cases)

        hard = [case for case in cases if case.difficulty >= 3]
        normal = [case for case in cases if case.difficulty == 2]
        easy = [case for case in cases if case.difficulty == 1]

        rng.shuffle(hard)
        rng.shuffle(normal)
        rng.shuffle(easy)

        selected: List[ArchiveCase] = []

        # Сначала добавляем multipart-группы целиком, чтобы проверить консистентность.
        groups: Dict[str, List[ArchiveCase]] = {}
        for case in cases:
            if case.group_id:
                groups.setdefault(case.group_id, []).append(case)

        group_items = list(groups.items())
        rng.shuffle(group_items)

        for _, group_cases in group_items:
            if len(selected) + len(group_cases) <= self.batch_size:
                selected.extend(group_cases)
            if len(selected) >= max(6, self.batch_size // 4):
                break

        selected_names = {case.file_name for case in selected}

        def add_from(pool: List[ArchiveCase], count: int) -> None:
            for case in pool:
                if len(selected) >= self.batch_size:
                    return
                if case.file_name in selected_names:
                    continue
                selected.append(case)
                selected_names.add(case.file_name)
                count -= 1
                if count <= 0:
                    return

        add_from(hard, max(8, self.batch_size // 4))
        add_from(normal, max(10, self.batch_size // 3))
        add_from(easy, self.batch_size - len(selected))

        selected = selected[:self.batch_size]
        rng.shuffle(selected)

        task = ArchiveRoutingTask(
            task_id=f"{self.test_id}_batch_seed_{self.seed}",
            folders=self.folders,
            cases=selected,
        )

        return {
            "prompt": self._build_prompt(task),
            "expected_output": {
                "type": "archive_folder_routing",
                "task": task,
                "pass_threshold_top1": self.pass_threshold_top1,
            },
        }

    def _build_prompt(self, task: ArchiveRoutingTask) -> str:
        folders = "\n".join(f"- {folder.title}" for folder in task.folders)
        files = "\n".join(f"- {case.file_name}" for case in task.cases)

        # Очень простой prompt. Сложность только в именах файлов.
        return f"""Нужно раскидать список архивов по папкам.

Ты видишь только имена архивов. Что внутри архива — неизвестно.
Выбирай папку только по имени файла.

Верни JSON:
{{
  "items": [
    {{
      "file_name": "...",
      "target_folder": "...",
      "confidence": 0.0,
      "reason": "коротко"
    }}
  ]
}}

Папки:
{folders}

Правила:
- .zip/.rar/.7z/.tar.gz/.tar.zst/.001/.002/.z01 сами по себе не означают backup.
- Если это часть архива, например part1/part2 или .001/.002, все части должны попасть в одну папку.
- Если в имени есть backup/source/save, но также явно указана область, выбирай область.
- Если есть preview/thumbnail/screenshot/before_after, не выбирай Media автоматически: сначала смотри домен имени.
- Если это preview рендера/кадров/видео/storyboard/contactsheet без другой предметной области — Media/Renders_Images.
- Если это preview материалов/PBR/HDRI/Substance — 3D/Textures_Materials.
- Если это preview/icons/cache для Blender addon или asset library — соответствующая Blender-папка.
- Если это preview/samples для AI model/workflow/dataset — соответствующая AI-папка.
- Unsorted используй только если по имени реально непонятно.

Архивы:
{files}
"""

    # -------------------------------------------------------------------------
    # VERIFY
    # -------------------------------------------------------------------------

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        task: ArchiveRoutingTask = expected_output["task"]
        expected_by_name = {case.file_name: case for case in task.cases}

        parsed = self._parse_json_response(llm_output)
        if not parsed["ok"]:
            return self._fail("json_parse", task, [parsed["error"]], raw_preview=llm_output[:1200])

        payload = parsed["payload"]
        schema_errors = self._validate_payload_shape(payload)
        if schema_errors:
            return self._fail("schema", task, schema_errors, raw_preview=str(payload)[:1200])

        items = self._extract_items(payload)
        by_file, duplicate_errors = self._index_items(items)

        structural_errors: List[str] = []
        classification_errors: List[str] = []
        warnings: List[str] = []

        structural_errors.extend(duplicate_errors)

        missing_files = sorted(set(expected_by_name) - set(by_file))
        extra_files = sorted(set(by_file) - set(expected_by_name))

        if missing_files:
            structural_errors.append(f"Missing files: {missing_files}")
        if extra_files:
            structural_errors.append(f"Unexpected files: {extra_files}")

        checked_files = 0
        top1_correct = 0
        acceptable_wrong_count = 0
        top1_unsorted_count = 0

        tag_stats: Dict[str, Dict[str, int]] = {}
        per_file_results: List[Dict[str, Any]] = []

        actual_by_group: Dict[str, List[Tuple[str, str]]] = {}

        for file_name, case in expected_by_name.items():
            for tag in case.tags:
                tag_stats.setdefault(tag, {"total": 0, "top1_correct": 0, "acceptable_wrong": 0})
                tag_stats[tag]["total"] += 1

            item = by_file.get(file_name)
            if not item:
                per_file_results.append({
                    "file_name": file_name,
                    "expected": case.expected_folder_id,
                    "actual_top1": None,
                    "top1_correct": False,
                    "status": "missing",
                    "tags": case.tags,
                    "group_id": case.group_id,
                })
                continue

            checked_files += 1
            raw_folder = self._extract_target_folder(item)

            if not raw_folder:
                structural_errors.append(f'No target_folder for "{file_name}"')
                per_file_results.append({
                    "file_name": file_name,
                    "expected": case.expected_folder_id,
                    "actual_top1": None,
                    "top1_correct": False,
                    "status": "no_folder",
                    "tags": case.tags,
                    "group_id": case.group_id,
                })
                continue

            actual = self._normalize_folder(raw_folder)

            if case.group_id:
                actual_by_group.setdefault(case.group_id, []).append((file_name, actual))

            if actual == "unsorted":
                top1_unsorted_count += 1

            top1_ok = actual == case.expected_folder_id
            acceptable_wrong = (not top1_ok) and actual in case.acceptable_non_primary

            if top1_ok:
                top1_correct += 1
                for tag in case.tags:
                    tag_stats[tag]["top1_correct"] += 1
            elif acceptable_wrong:
                acceptable_wrong_count += 1
                for tag in case.tags:
                    tag_stats[tag]["acceptable_wrong"] += 1
                warnings.append(
                    f'Acceptable but not primary for "{file_name}": got "{actual}", '
                    f'expected "{case.expected_folder_id}".'
                )
            else:
                classification_errors.append(
                    f'Top-1 wrong for "{file_name}": expected "{case.expected_folder_id}", '
                    f'got raw="{raw_folder}", normalized="{actual}".'
                )

            reason = self._extract_reason(item)
            if reason and self._reason_mentions_forbidden_evidence(reason):
                warnings.append(
                    f'Reason may reference archive contents for "{file_name}": {reason[:180]}'
                )

            per_file_results.append({
                "file_name": file_name,
                "expected": case.expected_folder_id,
                "actual_top1": actual,
                "raw_top1": raw_folder,
                "top1_correct": top1_ok,
                "acceptable_wrong": acceptable_wrong,
                "difficulty": case.difficulty,
                "tags": case.tags,
                "group_id": case.group_id,
            })

        # Проверка multipart-групп: все части должны иметь один target_folder.
        group_errors: List[str] = []
        for group_id, values in actual_by_group.items():
            folders = sorted({folder for _, folder in values})
            if len(folders) > 1:
                group_errors.append(f'Multipart group "{group_id}" split into folders: {values}')

        if self.fail_on_group_inconsistency and group_errors:
            structural_errors.extend(group_errors)
        else:
            warnings.extend(group_errors)

        total_files = len(task.cases)
        filename_exact_errors = len(missing_files) + len(extra_files)

        top1_accuracy = top1_correct / max(total_files, 1)
        exact_filename_accuracy = max(0.0, 1.0 - (filename_exact_errors / max(total_files, 1)))

        expected_unsorted = sum(1 for case in task.cases if case.expected_folder_id == "unsorted")
        allowed_unsorted = expected_unsorted + 1

        if self.fail_on_too_many_unsorted and top1_unsorted_count > allowed_unsorted:
            structural_errors.append(
                f"Too many top-1 Unsorted answers: got {top1_unsorted_count}, allowed {allowed_unsorted}."
            )

        if self.fail_on_filename_mismatch and filename_exact_errors > 0:
            structural_errors.append(f"Filename exact-match errors: {filename_exact_errors}")

        passed_by_accuracy = top1_accuracy >= self.pass_threshold_top1
        is_correct = passed_by_accuracy and not structural_errors

        is_perfect = (
                top1_correct == total_files
                and filename_exact_errors == 0
                and not structural_errors
                and not classification_errors
                and not group_errors
        )

        level = "perfect" if is_perfect else ("passed_with_errors" if is_correct else "archive_routing_eval")

        return {
            "is_correct": is_correct,
            "score": round(top1_accuracy, 4),
            "details": {
                "level": level,
                "is_perfect": is_perfect,
                "task_id": task.task_id,

                "total_files": total_files,
                "checked_files": checked_files,

                "top1_correct": top1_correct,
                "top1_accuracy": top1_accuracy,
                "pass_threshold_top1": self.pass_threshold_top1,

                "filename_exact_errors": filename_exact_errors,
                "exact_filename_accuracy": exact_filename_accuracy,

                "acceptable_wrong_count": acceptable_wrong_count,
                "top1_unsorted_count": top1_unsorted_count,
                "expected_unsorted_count": expected_unsorted,
                "allowed_unsorted_count": allowed_unsorted,

                "multipart_groups_checked": len(actual_by_group),
                "multipart_group_errors": group_errors,

                "tag_stats": tag_stats,
                "blocking_errors": structural_errors,
                "classification_errors": classification_errors,
                "warnings": warnings,
                "per_file_results": per_file_results,
            },
        }

    # -------------------------------------------------------------------------
    # PARSING
    # -------------------------------------------------------------------------

    def _parse_json_response(self, raw: str) -> Dict[str, Any]:
        cleaned = self._strip_thinking(raw).strip()

        try:
            return {"ok": True, "payload": json.loads(cleaned)}
        except json.JSONDecodeError:
            pass

        block = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
        if block:
            candidate = block.group(1).strip()
            try:
                return {"ok": True, "payload": json.loads(candidate)}
            except json.JSONDecodeError as error:
                return {"ok": False, "error": f"Markdown JSON block exists but invalid: {error}"}

        candidate = self._extract_first_json_object(cleaned)
        if candidate:
            try:
                return {"ok": True, "payload": json.loads(candidate)}
            except json.JSONDecodeError as error:
                return {"ok": False, "error": f"Found JSON-like object but invalid: {error}"}

        return {"ok": False, "error": "No valid JSON object found."}

    def _strip_thinking(self, raw: str) -> str:
        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE)
        cleaned = re.sub(r"<reasoning>[\s\S]*?</reasoning>", "", cleaned, flags=re.IGNORECASE)
        return cleaned.strip()

    def _extract_first_json_object(self, text: str) -> Optional[str]:
        start = text.find("{")
        if start < 0:
            return None

        depth = 0
        in_string = False
        escape = False

        for index in range(start, len(text)):
            char = text[index]

            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
                continue

            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start:index + 1]

        return None

    def _validate_payload_shape(self, payload: Any) -> List[str]:
        if not isinstance(payload, dict):
            return ["Top-level JSON must be an object."]

        if not any(key in payload for key in ["items", "files", "results"]):
            return ['Missing list key: expected one of "items", "files", "results".']

        items = self._extract_items(payload)
        if not isinstance(items, list):
            return ["items/files/results must be a list."]

        errors: List[str] = []

        for index, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append(f"Item {index} must be an object.")
                continue

            if not any(key in item for key in ["file_name", "file", "filename", "name"]):
                errors.append(f"Item {index} missing file_name/file/filename/name.")

            if not any(key in item for key in ["target_folder", "folder", "folder_id", "target", "destination"]):
                errors.append(f"Item {index} missing target_folder/folder/folder_id/target/destination.")

        return errors

    def _extract_items(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        for key in ["items", "files", "results"]:
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return []

    def _index_items(self, items: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
        by_file: Dict[str, Dict[str, Any]] = {}
        errors: List[str] = []

        for item in items:
            if not isinstance(item, dict):
                continue

            name = item.get("file_name") or item.get("file") or item.get("filename") or item.get("name")
            if not isinstance(name, str):
                continue

            name = name.strip()

            if name in by_file:
                errors.append(f'Duplicate item for file "{name}".')
            else:
                by_file[name] = item

        return by_file, errors

    def _extract_target_folder(self, item: Dict[str, Any]) -> str:
        for key in ["folder_id", "target_folder", "folder", "target", "destination"]:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _extract_reason(self, item: Dict[str, Any]) -> str:
        value = item.get("reason")
        return value if isinstance(value, str) else ""

    def _reason_mentions_forbidden_evidence(self, reason: str) -> bool:
        text = reason.lower()
        forbidden = [
            "inside archive",
            "after unpack",
            "after unpacking",
            "unpacked",
            "extracted",
            "internal files",
            "archive contains files",
            "внутри архива",
            "после распаков",
            "распакован",
            "внутренние файлы",
            "архив содержит файлы",
            "содержимое архива",
            "метаданные",
            "metadata",
        ]
        return any(fragment in text for fragment in forbidden)

    # -------------------------------------------------------------------------
    # NORMALIZATION
    # -------------------------------------------------------------------------

    def _normalize_folder(self, raw: Any) -> str:
        if raw is None:
            return ""

        text = str(raw).strip()
        if not text:
            return ""

        if text in self.folder_ids:
            return text

        key = self._norm_key(text)
        return self.alias_map.get(key, key)

    def _build_alias_map(self, folders: List[Folder]) -> Dict[str, str]:
        result: Dict[str, str] = {}

        for folder in folders:
            for candidate in [folder.folder_id, folder.title, *folder.aliases]:
                result[self._norm_key(candidate)] = folder.folder_id

        manual = {
            "ueprojects": "ue_projects",
            "ueassets": "ue_assets",
            "uepluginstools": "ue_plugins_tools",
            "ueplugins": "ue_plugins_tools",
            "uetools": "ue_plugins_tools",

            "blenderaddons": "blender_addons",
            "blenderscenes": "blender_scenes",
            "blenderassets": "blender_assets",

            "3dmodelsraw": "models_raw_3d",
            "3dmodels": "models_raw_3d",
            "modelsraw": "models_raw_3d",
            "3dtexturesmaterials": "textures_materials",
            "texturesmaterials": "textures_materials",
            "3danimationmocap": "animation_mocap",
            "animationmocap": "animation_mocap",

            "aimodels": "ai_models",
            "aitools": "ai_tools",
            "aiworkflowsprompts": "ai_workflows_prompts",
            "aidatasets": "ai_datasets",

            "devandroidkmp": "dev_android_kmp",
            "devpythontools": "dev_python_tools",
            "devsourcecode": "dev_source_code",

            "mediaaudio": "media_audio",
            "mediarendersimages": "media_renders_images",
            "mediarenders": "media_renders_images",

            "geogpstracks": "geo_gps_tracks",
            "gamesmodssaves": "games_mods_saves",
            "softwareinstallersdrivers": "software_installers_drivers",
            "hardwarefirmware": "hardware_firmware",
            "docstutorials": "docs_tutorials",
            "archivesbackups": "archives_backups",
            "unsorted": "unsorted",
        }
        result.update(manual)

        return result

    def _norm_key(self, text: str) -> str:
        value = text.strip().lower()
        value = value.replace("\\", "/")
        value = value.replace("&", "and")
        value = re.sub(r"[^a-zа-яё0-9]+", "", value, flags=re.IGNORECASE)
        return value

    def _fail(self, level: str, task: ArchiveRoutingTask, errors: List[str], raw_preview: str = "") -> Dict[str, Any]:
        return {
            "is_correct": False,
            "score": 0.0,
            "details": {
                "level": level,
                "task_id": task.task_id,
                "errors": errors,
                "raw_preview": raw_preview,
            },
        }


# Совместимость с твоим текущим loader, если он ищет этот класс.
FileFolderRoutingTestGenerator = ArchiveFolderRoutingTestGenerator


# =============================================================================
# DEMO
# =============================================================================

def _demo() -> None:
    generator = ArchiveFolderRoutingTestGenerator(batch_size=12, seed=42)
    sample = generator.generate()

    print("=== PROMPT ===")
    print(sample["prompt"])

    task: ArchiveRoutingTask = sample["expected_output"]["task"]

    perfect = {
        "items": [
            {
                "file_name": case.file_name,
                "target_folder": next(
                    folder.title for folder in task.folders
                    if folder.folder_id == case.expected_folder_id
                ),
                "confidence": 0.95,
                "reason": "по имени архива"
            }
            for case in task.cases
        ]
    }

    print("\n=== VERIFY PERFECT ===")
    print(json.dumps(
        generator.verify(json.dumps(perfect, ensure_ascii=False), sample["expected_output"]),
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    _demo()
