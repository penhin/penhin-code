//! Files, user-selected attachments and Git actions for a local workspace.
use crate::executable;
use base64::{engine::general_purpose::STANDARD, Engine};
use ignore::WalkBuilder;
use serde_json::{json, Value};
use std::env;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub fn root(path: &Path) -> Result<PathBuf, String> {
    let dir = dunce::canonicalize(path).map_err(|e| format!("无法打开工作区 {e}"))?;
    if !dir.is_dir() {
        return Err("请选择一个项目目录。".into());
    }
    Ok(dir)
}

fn relative(root: &Path, target: &Path) -> Result<String, String> {
    let name = target
        .strip_prefix(root)
        .map_err(|_| "请只引用当前工作区内的文件或目录。")?;
    if name.as_os_str().is_empty() {
        return Err("请选择项目中的文件或子目录。".into());
    }
    Ok(name
        .to_str()
        .ok_or("文件名不是有效的 Unicode")?
        .replace(std::path::MAIN_SEPARATOR, "/"))
}

pub fn suggestions(path: &Path, query: &str) -> Result<Vec<String>, String> {
    let root = root(path)?;
    let query = query.replace('\\', "/").to_lowercase();
    let mut matches = Vec::new();
    let walk = WalkBuilder::new(&root)
        .require_git(false)
        .hidden(false)
        .follow_links(false)
        .filter_entry(|entry| {
            entry.depth() == 0
                || !matches!(
                    entry.file_name().to_str(),
                    Some(".git" | ".penhin" | ".hg" | ".svn")
                )
        })
        .build();
    for entry in walk.flatten().skip(1).take(120_000) {
        let Some(kind) = entry.file_type() else {
            continue;
        };
        if !kind.is_file() && !kind.is_dir() {
            continue;
        }
        let Ok(mut name) = relative(&root, entry.path()) else {
            continue;
        };
        let lower = name.to_lowercase();
        if !lower.contains(&query) {
            continue;
        }
        let prefix = lower.starts_with(&query)
            || lower
                .rsplit('/')
                .next()
                .is_some_and(|s| s.starts_with(&query));
        if kind.is_dir() {
            name.push('/');
        }
        matches.push((!prefix, name.matches('/').count(), !kind.is_dir(), name));
        if matches.len() == 512 {
            matches.sort_unstable();
            matches.truncate(32);
        }
    }
    matches.sort_unstable();
    Ok(matches.into_iter().take(24).map(|(_, _, _, p)| p).collect())
}

// Only paths from a native picker or a real drop event reach this function.
// A frontend request cannot supply an arbitrary path to read an external image.
pub fn attachments(path: &Path, paths: Vec<PathBuf>) -> Result<Value, String> {
    let root = root(path)?;
    let mut files = Vec::new();
    let mut images = Vec::new();
    let mut bytes = 0;
    for file in paths {
        let target = dunce::canonicalize(&file).map_err(|e| e.to_string())?;
        let kind = target
            .extension()
            .and_then(|s| s.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        if target.is_file() && matches!(kind.as_str(), "png" | "jpg" | "jpeg" | "webp") {
            if file.is_symlink() && !target.starts_with(&root) {
                return Err("图片链接指向工作区以外。".into());
            }
            let mut data = Vec::new();
            const LIMIT: usize = 5 * 1024 * 1024;
            File::open(&target)
                .and_then(|f| f.take((LIMIT + 1) as u64).read_to_end(&mut data))
                .map_err(|e| e.to_string())?;
            bytes += data.len();
            if data.len() > LIMIT || bytes > 12 * 1024 * 1024 || images.len() >= 4 {
                return Err("最多 4 张图片，单张不超过 5 MiB，总计不超过 12 MiB。".into());
            }
            let mime = match kind.as_str() {
                "png" if data.starts_with(b"\x89PNG\r\n\x1a\n") => "png",
                "jpeg" | "jpg" if data.starts_with(b"\xff\xd8\xff") => "jpeg",
                "webp" if data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP") => "webp",
                _ => return Err("无法识别图片格式。".into()),
            };
            images.push(format!(
                "data:image/{mime};base64,{}",
                STANDARD.encode(data)
            ));
        } else {
            let mut name = relative(&root, &target)?;
            if target.is_dir() {
                name.push('/');
            }
            files.push(name);
        }
    }
    Ok(json!({"files":files,"images":images}))
}

pub fn open_file(path: &Path, name: &str) -> Result<(), String> {
    let root = root(path)?;
    let target = dunce::canonicalize(root.join(name)).map_err(|_| "文件已不存在或不可访问。")?;
    relative(&root, &target)?;
    if !target.is_file() {
        return Err("只能打开工作区内的文件。".into());
    }
    // No shell, file associations or workspace-controlled launch commands.
    let editors: Vec<PathBuf> = if let Some(editor) = env::var_os("PENHIN_EDITOR") {
        let editor = PathBuf::from(editor);
        if !editor.is_absolute() {
            return Err("PENHIN_EDITOR 需要编辑器可执行文件的绝对路径。".into());
        }
        vec![editor]
    } else {
        #[cfg(windows)]
        {
            [
                ("LOCALAPPDATA", r"Programs\Microsoft VS Code\Code.exe"),
                ("ProgramFiles", r"Microsoft VS Code\Code.exe"),
                ("SystemRoot", r"System32\notepad.exe"),
            ]
            .into_iter()
            .filter_map(|(var, exe)| env::var_os(var).map(|p| PathBuf::from(p).join(exe)))
            .collect()
        }
        #[cfg(target_os = "macos")]
        {
            vec![PathBuf::from("/usr/bin/open")]
        }
        #[cfg(not(any(windows, target_os = "macos")))]
        {
            [
                "code",
                "codium",
                "zed",
                "gnome-text-editor",
                "kate",
                "gedit",
                "mousepad",
            ]
            .map(PathBuf::from)
            .to_vec()
        }
    };
    for editor in editors {
        let mut cmd = Command::new(&editor);
        #[cfg(target_os = "macos")]
        if editor == Path::new("/usr/bin/open") {
            cmd.arg("-t");
        }
        if let Ok(mut child) = cmd.arg(&target).spawn() {
            std::thread::spawn(move || {
                let _ = child.wait();
            });
            return Ok(());
        }
    }
    Err("找不到图形编辑器，可用 PENHIN_EDITOR 指定编辑器的绝对路径。".into())
}

fn git(path: &Path, args: &[&str]) -> Result<String, String> {
    let output = executable("git")
        .stdin(Stdio::null())
        .current_dir(path)
        .env("LC_ALL", "C")
        .env("GIT_TERMINAL_PROMPT", "0")
        .args(["--no-optional-locks", "-c", "core.fsmonitor=false"])
        .args(args)
        .output()
        .map_err(|_| "找不到 Git。")?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr)
            .trim()
            .chars()
            .take(600)
            .collect());
    }
    String::from_utf8(output.stdout).map_err(|_| "分支名称不是有效的 Unicode".into())
}

pub fn git_state(path: &Path, details: bool) -> Result<Value, String> {
    let path = root(path)?;
    let output = git(
        &path,
        &[
            "status",
            "--porcelain=v1",
            "--no-renames",
            "-z",
            "--untracked-files=normal",
        ],
    )?;
    let branch = git(&path, &["symbolic-ref", "--short", "--quiet", "HEAD"])
        .or_else(|_| git(&path, &["rev-parse", "--short", "HEAD"]))?;
    let mut state = json!({"branch":branch.trim(),"dirty":output.split_terminator('\0').count()});
    if details {
        let refs = git(
            &path,
            &[
                "for-each-ref",
                "--sort=-committerdate",
                "--format=%(refname:strip=2)",
                "refs/heads/",
            ],
        )?;
        state["branches"] = json!(refs.lines().collect::<Vec<_>>());
    }
    Ok(state)
}

pub(super) fn switch(path: &Path, name: &str) -> Result<Value, String> {
    let state = git_state(path, true)?;
    if state["dirty"] != 0 {
        return Err("工作区有未提交的改动，请先提交或暂存到 stash。".into());
    }
    if name.starts_with('-')
        || !state["branches"]
            .as_array()
            .unwrap()
            .iter()
            .any(|x| x == name)
    {
        return Err("请选择已有的本地分支。".into());
    }
    git(path, &["switch", "--no-guess", "--", name])?;
    git_state(path, true)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn project(test: &str) -> PathBuf {
        let path = env::temp_dir().join(format!(
            "penhin-desktop-{test}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&path).unwrap();
        path
    }
    #[test]
    fn suggestions_and_attachments_respect_boundaries() {
        let path = project("references");
        let folder = path.join("名字");
        std::fs::create_dir(&folder).unwrap();
        std::fs::write(path.join(".gitignore"), "*.log\n").unwrap();
        std::fs::write(folder.join("a.log"), "").unwrap();
        std::fs::write(folder.join("a.rs"), "").unwrap();
        assert_eq!(suggestions(&path, "名字").unwrap(), ["名字/", "名字/a.rs"]);
        let picture = path.join("pixel.png");
        std::fs::write(&picture, b"\x89PNG\r\n\x1a\n").unwrap();
        let data = attachments(&path, vec![folder, picture]).unwrap();
        assert_eq!(data["files"], json!(["名字/"]));
        assert_eq!(data["images"][0], "data:image/png;base64,iVBORw0KGgo=");
        assert!(attachments(&path, vec![path.parent().unwrap().into()]).is_err());
        assert!(open_file(&path, "..").is_err());
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn switch_only_clean_known_branches() {
        let path = project("branch");
        git(&path, &["init", "-b", "main"]).unwrap();
        git(
            &path,
            &[
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--allow-empty",
                "-m",
                "start",
            ],
        )
        .unwrap();
        git(&path, &["branch", "feature"]).unwrap();
        assert!(switch(&path, "--detach").is_err());
        assert_eq!(switch(&path, "feature").unwrap()["branch"], "feature");
        std::fs::write(path.join("draft"), "unchanged").unwrap();
        assert!(switch(&path, "main").is_err());
        assert_eq!(git_state(&path, false).unwrap()["branch"], "feature");
        std::fs::remove_dir_all(path).unwrap();
    }
}
