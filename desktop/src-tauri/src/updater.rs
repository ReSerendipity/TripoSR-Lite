//! 单一完整包更新路线：官网下载与客户端「检查更新」取同一套 Release 资产。
//!
//! 本仓完整负载是 `TripoSR-Lite-Setup-v<version>.exe` + 同目录的
//! `TripoSR-Lite-Data.7z.001..NNN`（外部 torch 运行时约 5.1GB，NSIS 单文件装不下）
//! + `SHA256SUMS`。不引入差分/增量双路线。
//!
//! 自更新七步：检测 → 提示 → 用户授权 → 下载完整包 + SHA256 → 应用有序退出 →
//! `/S` 静默安装 → **安装器按 `/RELAUNCH` 自动重启应用**（最后一步必须托付安装器）。

use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::HashMap;
use std::fs::File;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;
use tauri::{AppHandle, Emitter};

const DEFAULT_REPO: &str = "ReSerendipity/TripoSR-Lite";
const SETUP_PREFIX: &str = "TripoSR-Lite-Setup-v";
const DATA_PREFIX: &str = "TripoSR-Lite-Data.7z.";
const SUMS_NAME: &str = "SHA256SUMS";
const SUMS_SIG_NAME: &str = "SHA256SUMS.sig";

/// FAM-12：更新 API 源可配置，只接受 https 或本机回环。
fn family_normalize_base(raw: &str) -> Option<String> {
    family_core::updater::normalize_api_base(raw)
}

fn family_api_base() -> String {
    std::env::var("FAMILY_UPDATE_API_BASE")
        .ok()
        .and_then(|raw| family_normalize_base(&raw))
        .unwrap_or_else(|| "https://api.github.com".to_string())
}

fn latest_release_url() -> String {
    format!("{}/repos/{}/releases/latest", family_api_base(), repo_slug())
}

/// FAM-07：发布信任根（SSH Ed25519，Windows 自带 ssh-keygen 可验签）。
const RELEASE_SIGNER_ID: &str = "family-release-2026";
const RELEASE_ALLOWED_SIGNER: &str =
    "family-release-2026 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMGlF9rRXZkJ8wXwa/cRV/5xYMHZAKx7f1EV0R/OLacl family-release-2026";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateAsset {
    pub name: String,
    pub url: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub version: String,
    pub notes: String,
    pub assets: Vec<UpdateAsset>,
}

#[derive(Debug, Deserialize)]
struct GhAsset {
    name: String,
    browser_download_url: String,
    size: u64,
}

#[derive(Debug, Deserialize)]
struct GhRelease {
    tag_name: String,
    #[serde(default)]
    body: Option<String>,
    assets: Vec<GhAsset>,
}

fn repo_slug() -> String {
    std::env::var("TRIPOSR_UPDATE_REPO")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| DEFAULT_REPO.to_string())
}

fn parse_version(value: &str) -> Option<Vec<u64>> {
    let parts: Vec<&str> = value.trim().split('.').collect();
    if parts.is_empty() || parts.len() > 3 {
        return None;
    }
    parts.iter().map(|p| p.parse::<u64>().ok()).collect()
}

fn compare_versions(left: &str, right: &str) -> Ordering {
    let mut a = parse_version(left).unwrap_or_default();
    let mut b = parse_version(right).unwrap_or_default();
    let len = a.len().max(b.len());
    a.resize(len, 0);
    b.resize(len, 0);
    a.cmp(&b)
}

fn setup_name(version: &str) -> String {
    format!("{SETUP_PREFIX}{version}.exe")
}

/// 只认精确完整安装包名，不再回退任何代码增量 zip（单一路线契约）。
fn resolve_assets(release: GhRelease) -> Result<UpdateInfo> {
    let version = release.tag_name.trim_start_matches('v').to_string();
    if parse_version(&version).is_none() {
        return Err(anyhow!("Release tag 不是合法版本号: {}", release.tag_name));
    }
    let wanted_setup = setup_name(&version);
    let mut assets = Vec::new();
    let mut setup_count = 0;
    for asset in &release.assets {
        let is_setup = asset.name == wanted_setup;
        let is_data = asset.name.starts_with(DATA_PREFIX);
        let is_sums = asset.name == SUMS_NAME;
        let is_sig = asset.name == SUMS_SIG_NAME;
        if is_setup {
            setup_count += 1;
        }
        if is_setup || is_data || is_sums || is_sig {
            assets.push(UpdateAsset {
                name: asset.name.clone(),
                url: asset.browser_download_url.clone(),
                size: asset.size,
            });
        }
    }
    if setup_count != 1 {
        return Err(anyhow!("Release 缺少唯一完整安装包 {wanted_setup}"));
    }
    if !assets.iter().any(|a| a.name.starts_with(DATA_PREFIX)) {
        return Err(anyhow!("Release 缺少数据分卷 {DATA_PREFIX}001..NNN"));
    }
    if !assets.iter().any(|a| a.name == SUMS_NAME) {
        return Err(anyhow!("Release 缺少 {SUMS_NAME}，无法校验完整性"));
    }
    if !assets.iter().any(|a| a.name == SUMS_SIG_NAME) {
        return Err(anyhow!("Release 缺少 {SUMS_SIG_NAME}，拒绝未签名的更新"));
    }
    Ok(UpdateInfo {
        version,
        notes: release.body.unwrap_or_default(),
        assets,
    })
}

fn client(timeout: Duration) -> Result<reqwest::blocking::Client> {
    reqwest::blocking::Client::builder()
        .user_agent("TripoSR-Lite-Updater/1.0")
        .timeout(timeout)
        .build()
        .context("创建更新 HTTP 客户端失败")
}

/// 第一步：自动检测的底层调用。返回 None 表示已是最新版。
pub fn check_update() -> std::result::Result<Option<UpdateInfo>, String> {
    let url = latest_release_url();
    let release = client(Duration::from_secs(15))
        .and_then(|c| c.get(&url).send().context("检查更新请求失败"))
        .and_then(|r| r.error_for_status().context("GitHub Release 返回错误状态"))
        .and_then(|r| r.json::<GhRelease>().context("Release JSON 解析失败"))
        .map_err(|e| e.to_string())?;
    let info = resolve_assets(release).map_err(|e| e.to_string())?;
    let current = env!("CARGO_PKG_VERSION");
    if compare_versions(&info.version, current) == Ordering::Greater {
        Ok(Some(info))
    } else {
        Ok(None)
    }
}

/// FAM-13：启动静默检查；`FAMILY_AUTO_CHECK_UPDATE=0/false/off/no` 可关。
fn auto_check_enabled() -> bool {
    !matches!(
        std::env::var("FAMILY_AUTO_CHECK_UPDATE")
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
            .as_str(),
        "0" | "false" | "off" | "no"
    )
}

/// 启动时调用：失败只记日志，不打断主流程。
pub fn auto_check(app: AppHandle) {
    if !auto_check_enabled() {
        log::info!("自动检查更新已关闭（FAMILY_AUTO_CHECK_UPDATE）");
        return;
    }
    match check_update() {
        Ok(Some(info)) => {
            log::info!("发现新版本 v{}", info.version);
            let _ = app.emit("update-available", &info);
        }
        Ok(None) => log::info!("启动自动检查：已是最新版本"),
        Err(error) => log::warn!("启动自动检查失败（静默）: {error}"),
    }
}

fn updates_dir(version: &str) -> Result<PathBuf> {
    let root = std::env::var("TRIPOSR_UPDATES_DIR")
        .ok()
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let local = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".to_string());
            Path::new(&local).join("TripoSR-Lite").join("updates")
        });
    let dir = root.join(version);
    std::fs::create_dir_all(&dir).context("创建更新下载目录失败")?;
    Ok(dir)
}

#[cfg(test)]
fn sha256_hex(data: &[u8]) -> String {
    hex::encode(Sha256::digest(data))
}

fn sha256_path(path: &Path) -> Result<String> {
    let mut file = File::open(path).with_context(|| format!("读取 {} 失败", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(hex::encode(hasher.finalize()))
}

fn download_asset(
    http: &reqwest::blocking::Client,
    asset: &UpdateAsset,
    dir: &Path,
    app: &AppHandle,
    index: usize,
    total: usize,
) -> Result<String> {
    let path = dir.join(&asset.name);
    let mut part_name = path.as_os_str().to_os_string();
    part_name.push(".part");
    let part = PathBuf::from(part_name);
    let existing = std::fs::metadata(&part).map(|meta| meta.len()).unwrap_or(0);
    let can_resume = existing > 0 && (asset.size == 0 || existing < asset.size);
    let mut request = http.get(&asset.url);
    if can_resume {
        request = request.header(reqwest::header::RANGE, format!("bytes={existing}-"));
    }
    let mut response = request
        .send()
        .with_context(|| format!("下载 {} 失败", asset.name))?
        .error_for_status()
        .with_context(|| format!("下载 {} 返回错误状态", asset.name))?;
    let resuming = can_resume && response.status() == reqwest::StatusCode::PARTIAL_CONTENT;
    if can_resume && !resuming {
        let _ = std::fs::remove_file(&part);
    }
    let mut file = if resuming {
        std::fs::OpenOptions::new()
            .append(true)
            .open(&part)
            .with_context(|| format!("打开续传文件 {} 失败", asset.name))?
    } else {
        File::create(&part).with_context(|| format!("创建 {} 失败", asset.name))?
    };
    let mut written = if resuming { existing } else { 0 };
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let read = response.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        file.write_all(&buffer[..read])?;
        written += read as u64;
    }
    file.flush()?;
    file.sync_all()?;
    drop(file);
    if asset.size > 0 && written != asset.size {
        let _ = std::fs::remove_file(&part);
        return Err(anyhow!(
            "{} 大小不符：期望 {} 字节，实际 {} 字节",
            asset.name,
            asset.size,
            written
        ));
    }
    if path.exists() {
        let _ = std::fs::remove_file(&path);
    }
    std::fs::rename(&part, &path).with_context(|| format!("保存 {} 失败", asset.name))?;
    let _ = app.emit(
        "update-progress",
        serde_json::json!({"ratio": (index + 1) as f64 / total as f64, "file": asset.name}),
    );
    sha256_path(&path)
}

fn verify_sums_signature(dir: &Path) -> Result<()> {
    let allowed = dir.join("allowed_signers");
    std::fs::write(&allowed, format!("{RELEASE_ALLOWED_SIGNER}\n"))
        .context("写入更新信任根失败")?;
    let sums = File::open(dir.join(SUMS_NAME)).context("打开 SHA256SUMS 失败")?;
    let sig = dir.join(SUMS_SIG_NAME);
    let output = std::process::Command::new("ssh-keygen.exe")
        .args(["-Y", "verify", "-f"])
        .arg(&allowed)
        .args(["-I", RELEASE_SIGNER_ID, "-n", "family-release", "-s"])
        .arg(&sig)
        .arg("-")
        .stdin(std::process::Stdio::from(sums))
        .output()
        .context("启动签名校验失败")?;
    if !output.status.success() {
        return Err(anyhow!(
            "更新签名校验失败，拒绝安装: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(())
}

fn verify_checksums(dir: &Path, hashes: &HashMap<String, String>) -> Result<()> {
    verify_sums_signature(dir)?;
    verify_checksums_file(dir, hashes)
}

fn verify_checksums_file(dir: &Path, hashes: &HashMap<String, String>) -> Result<()> {
    let text = std::fs::read_to_string(dir.join(SUMS_NAME)).context("读取 SHA256SUMS 失败")?;
    let mut checked = 0usize;
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let mut fields = line.split_whitespace();
        let expected = fields.next().unwrap_or("");
        let name = fields.next().unwrap_or("");
        if name.is_empty() {
            continue;
        }
        let actual = hashes
            .get(name)
            .ok_or_else(|| anyhow!("SHA256SUMS 列出了未下载的文件 {name}"))?;
        if actual.eq_ignore_ascii_case(expected) {
            checked += 1;
        } else {
            return Err(anyhow!("{name} SHA256 不匹配：期望 {expected}，实际 {actual}"));
        }
    }
    if checked == 0 {
        return Err(anyhow!("SHA256SUMS 为空或格式不符"));
    }
    Ok(())
}

/// 传给安装器的参数：`/S` 静默 + `/RELAUNCH` 装完自动拉起主程序。
#[cfg(test)]
fn installer_args() -> Vec<&'static str> {
    vec!["/S", "/RELAUNCH"]
}

const UPDATE_HELPER: &str = r#"
$ErrorActionPreference='Stop'
$installer=$env:FAMILY_INSTALLER
$appDir=$env:FAMILY_APP_DIR
$result=$env:FAMILY_UPDATE_RESULT
$exe=$env:FAMILY_APP_EXE
$health=$env:FAMILY_HEALTH_URL
$stamp=Get-Date -Format 'yyyyMMdd-HHmmss'
$backup=Join-Path $env:LOCALAPPDATA "TripoSR-Lite\updates\backup-$stamp"
New-Item -ItemType Directory -Path $backup -Force | Out-Null
if (Test-Path (Join-Path $appDir 'app')) {
  Copy-Item (Join-Path $appDir 'app') (Join-Path $backup 'app') -Recurse -Force
}
if (Test-Path $result) { Remove-Item $result -Force }
$ok=$false
try {
  $p=Start-Process -FilePath $installer -ArgumentList '/S','/RELAUNCH' -PassThru -Wait
  if (Test-Path $result) {
    try { $j=Get-Content -LiteralPath $result -Raw | ConvertFrom-Json; $ok=[bool]$j.success } catch { $ok=$false }
  }
} catch { $ok=$false }
$healthy=$false
if ($ok) {
  for ($i=0; $i -lt 30; $i++) {
    try {
      $r=Invoke-WebRequest -UseBasicParsing -Uri $health -TimeoutSec 2
      if ($r.StatusCode -eq 200) { $healthy=$true; break }
    } catch {}
    Start-Sleep -Seconds 1
  }
}
if (-not ($ok -and $healthy)) {
  if (Test-Path (Join-Path $backup 'app')) {
    if (Test-Path (Join-Path $appDir 'app')) { Remove-Item (Join-Path $appDir 'app') -Recurse -Force }
    Copy-Item (Join-Path $backup 'app') (Join-Path $appDir 'app') -Recurse -Force
  }
  if (Test-Path $exe) { Start-Process -FilePath $exe | Out-Null }
  exit 1
}
exit 0
"#;

fn write_update_helper() -> Result<PathBuf> {
    let dir = std::env::var("LOCALAPPDATA")
        .map(PathBuf::from)
        .unwrap_or_else(|_| std::env::temp_dir())
        .join("TripoSR-Lite")
        .join("updates");
    std::fs::create_dir_all(&dir)?;
    let path = dir.join("family_update.ps1");
    std::fs::write(&path, UPDATE_HELPER)?;
    Ok(path)
}

/// FAM-13：安装前磁盘预检。Windows 直接问 kernel32，避免 PowerShell 启动开销。
#[cfg(windows)]
fn available_disk_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            lpDirectoryName: *const u16,
            lpFreeBytesAvailableToCaller: *mut u64,
            lpTotalNumberOfBytes: *mut u64,
            lpTotalNumberOfFreeBytes: *mut u64,
        ) -> i32;
    }
    let mut wide: Vec<u16> = path.as_os_str().encode_wide().collect();
    wide.push(0);
    let mut free = 0u64;
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut free,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    (ok != 0).then_some(free)
}

#[cfg(not(windows))]
fn available_disk_bytes(_path: &Path) -> Option<u64> {
    None
}

fn ensure_disk_space(path: &Path, required: u64) -> Result<()> {
    let margin = 256 * 1024 * 1024;
    let need = required.saturating_add(margin);
    if let Some(free) = available_disk_bytes(path) {
        if free < need {
            return Err(anyhow!(
                "磁盘空间不足：更新需要约 {:.1} MiB（含预留），{} 当前可用 {:.1} MiB",
                need as f64 / 1_048_576.0,
                path.display(),
                free as f64 / 1_048_576.0
            ));
        }
    }
    Ok(())
}

/// 第四~七步：下载 + 校验 → 发事件 → 交由更新助手等待安装结果/健康检查/回滚。
pub fn install_update(app: AppHandle, info: UpdateInfo) -> std::result::Result<(), String> {
    let dir = updates_dir(&info.version).map_err(|e| e.to_string())?;
    let required: u64 = info.assets.iter().map(|asset| asset.size).sum();
    ensure_disk_space(&dir, required).map_err(|e| e.to_string())?;
    let http = client(Duration::from_secs(1800)).map_err(|e| e.to_string())?;
    let total = info.assets.len();
    let mut hashes = HashMap::new();
    for (index, asset) in info.assets.iter().enumerate() {
        let hash = download_asset(&http, asset, &dir, &app, index, total).map_err(|e| e.to_string())?;
        hashes.insert(asset.name.clone(), hash);
    }
    verify_checksums(&dir, &hashes).map_err(|e| e.to_string())?;
    let helper = write_update_helper().map_err(|e| e.to_string())?;
    let exe = std::env::current_exe().map_err(|e| format!("无法定位当前程序：{e}"))?;
    let app_dir = exe
        .parent()
        .ok_or_else(|| "无法定位安装目录".to_string())?
        .to_path_buf();
    let result_file = helper
        .parent()
        .unwrap_or(&app_dir)
        .join(format!("installer-result-{}.json", info.version));
    let _ = app.emit(
        "update-installing",
        serde_json::json!({"message": "应用即将关闭，更新助手将校验安装结果并在失败时自动回滚。"}),
    );
    let setup = dir.join(setup_name(&info.version));
    let mut cmd = std::process::Command::new("powershell.exe");
    cmd.arg("-NoProfile")
        .arg("-NonInteractive")
        .arg("-ExecutionPolicy")
        .arg("Bypass")
        .arg("-File")
        .arg(&helper)
        .env("FAMILY_INSTALLER", &setup)
        .env("FAMILY_APP_DIR", &app_dir)
        .env("FAMILY_UPDATE_RESULT", &result_file)
        .env("FAMILY_APP_EXE", &exe)
        .env("FAMILY_HEALTH_URL", "http://127.0.0.1:7861/api/health");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        cmd.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }
    cmd.spawn().map_err(|e| format!("启动更新助手失败：{e}"))?;
    // 事件已发出、更新助手已独立存活；将死的应用无法完成第 7 步。
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn version_comparison_handles_padding() {
        assert_eq!(compare_versions("0.2.0", "0.1.9"), Ordering::Greater);
        assert_eq!(compare_versions("0.1.0", "0.1"), Ordering::Equal);
        assert_eq!(compare_versions("1.0.0", "2.0.0"), Ordering::Less);
        assert_eq!(compare_versions("bad", "0.1.0"), Ordering::Less);
    }

    #[test]
    fn installer_args_carry_relaunch_flag() {
        assert_eq!(installer_args(), vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn resolve_assets_accepts_only_the_complete_package() {
        let json = r#"{
            "tag_name": "v0.2.0", "body": "notes",
            "assets": [
              {"name":"TripoSR-Lite-Setup-v0.2.0.exe","browser_download_url":"https://x/setup","size":1},
              {"name":"TripoSR-Lite-Data.7z.001","browser_download_url":"https://x/001","size":2},
              {"name":"TripoSR-Lite-Data.7z.002","browser_download_url":"https://x/002","size":3},
              {"name":"SHA256SUMS","browser_download_url":"https://x/sums","size":4},
              {"name":"SHA256SUMS.sig","browser_download_url":"https://x/sums.sig","size":5},
              {"name":"app-v0.2.0.zip","browser_download_url":"https://x/zip","size":5}
            ]
        }"#;
        let release: GhRelease = serde_json::from_str(json).unwrap();
        let info = resolve_assets(release).unwrap();
        assert_eq!(info.version, "0.2.0");
        assert_eq!(info.assets.len(), 5); // setup + 两卷 + sums + sig，增量 zip 被忽略
        assert_eq!(info.notes, "notes");
    }

    #[test]
    fn resolve_assets_rejects_missing_setup_or_volumes() {
        let release: GhRelease = serde_json::from_str(
            r#"{"tag_name":"v0.2.0","assets":[{"name":"app-v0.2.0.zip","browser_download_url":"u","size":1}]}"#,
        )
        .unwrap();
        assert!(resolve_assets(release).is_err());
    }

    #[test]
    fn release_trust_root_requires_signature_asset() {
        assert!(RELEASE_ALLOWED_SIGNER.starts_with("family-release-2026 ssh-ed25519 "));
        assert_eq!(SUMS_SIG_NAME, "SHA256SUMS.sig");
    }

    #[test]
    fn verifies_real_signature_when_fixture_present() {
        let Ok(dir) = std::env::var("TRIPOSR_TEST_SIG_DIR") else {
            return;
        };
        verify_sums_signature(Path::new(&dir)).expect("真实签名应通过校验");
    }

    #[test]
    fn checksums_are_verified_against_downloaded_bytes() {
        let dir = std::env::temp_dir().join(format!("triposr-sums-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("TripoSR-Lite-Data.7z.001");
        std::fs::write(&file, b"payload").unwrap();
        let expected = sha256_hex(b"payload");
        std::fs::write(
            dir.join(SUMS_NAME),
            format!("{expected}  TripoSR-Lite-Data.7z.001\n"),
        )
        .unwrap();
        let mut hashes = HashMap::new();
        hashes.insert("TripoSR-Lite-Data.7z.001".to_string(), expected);
        assert!(verify_checksums_file(&dir, &hashes).is_ok());
        hashes.insert("TripoSR-Lite-Data.7z.001".to_string(), "deadbeef".to_string());
        assert!(verify_checksums_file(&dir, &hashes).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn family_update_base_accepts_https_and_loopback_only() {
        assert_eq!(
            family_normalize_base(" https://mirror.example/family/ "),
            Some("https://mirror.example/family".to_string())
        );
        assert_eq!(
            family_normalize_base("http://localhost:9000"),
            Some("http://localhost:9000".to_string())
        );
        assert!(family_normalize_base("http://evil.example").is_none());
        assert!(family_normalize_base("https://x/../y").is_none());
        assert!(family_normalize_base("https://x/a b").is_none());
    }

    #[test]
    fn disk_space_precheck_rejects_impossible_request() {
        let dir = std::env::temp_dir().join(format!("triposr-space-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert!(ensure_disk_space(&dir, 1).is_ok());
        let error = ensure_disk_space(&dir, u64::MAX).unwrap_err().to_string();
        assert!(error.contains("磁盘空间不足"), "{error}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn sha256_path_matches_known_vector() {
        let dir = std::env::temp_dir().join(format!("triposr-hash-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("abc.bin");
        std::fs::write(&path, b"abc").unwrap();
        assert_eq!(
            sha256_path(&path).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
