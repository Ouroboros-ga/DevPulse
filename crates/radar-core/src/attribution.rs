use std::fs;
use std::path::{Path, PathBuf};

use crate::models::{ProcessBrief, ProjectAttribution};

const PROJECT_MARKERS: &[&str] = &[
    ".git",
    "package.json",
    "Cargo.toml",
    "pyproject.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "deno.json",
];

/// 从路径中剔除 node_modules / .venv / target / dist 等内部子目录，回到真正的项目/包根
fn strip_internal_suffix(path: &str) -> PathBuf {
    let normalized = path.replace('/', "\\");
    let lower = normalized.to_ascii_lowercase();
    let markers = [
        "\\node_modules\\",
        "\\.venv\\",
        "\\venv\\",
        "\\__pycache__\\",
        "\\target\\debug\\",
        "\\target\\release\\",
        "\\dist\\",
        "\\build\\",
        "\\.next\\",
    ];

    let mut cut_at = normalized.len();
    for m in markers {
        if let Some(pos) = lower.find(m) {
            if pos < cut_at {
                cut_at = pos;
            }
        }
    }

    PathBuf::from(&normalized[..cut_at])
}

/// 判断一个路径是否是无项目意义的 Windows 系统或软件安装目录
fn is_generic_dir(p: &str) -> bool {
    let l = p.to_ascii_lowercase().replace('/', "\\");
    l.starts_with("c:\\windows")
        || l.starts_with("c:\\program files")
        || l.contains("\\appdata\\local\\programs\\")
        || l.contains("\\appdata\\roaming\\uv\\python")
        || l.contains("\\appdata\\local\\microsoft\\windowsapps")
        || l == "c:\\"
        || l == "d:\\"
        || l == "e:\\"
}

/// 从命令行提取候选本地路径（支持带空格的引号路径）
pub fn extract_candidate_paths_from_cmd(cmd: &str) -> Vec<PathBuf> {
    let mut results = Vec::new();
    let bytes = cmd.as_bytes();
    let mut i = 0;

    while i < bytes.len() {
        // 引号包裹路径
        if bytes[i] == b'"' {
            if let Some(end_rel) = cmd[i + 1..].find('"') {
                let inner = cmd[i + 1..i + 1 + end_rel].trim();
                if looks_like_windows_abs_path(inner) && !is_generic_dir(inner) {
                    results.push(strip_internal_suffix(inner));
                }
                i += end_rel + 2;
                continue;
            }
            // A truncated command line has no closing quote. Do not rescan the
            // same byte or attribute fragments after it to an unrelated project.
            break;
        }

        // 非引号空白分隔 token
        let start = i;
        while i < bytes.len() && !bytes[i].is_ascii_whitespace() && bytes[i] != b'"' {
            i += 1;
        }
        let tok = cmd[start..i].trim_matches(['\'', ',', ';']);
        if looks_like_windows_abs_path(tok) && !is_generic_dir(tok) {
            results.push(strip_internal_suffix(tok));
        }

        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
    }

    results
}

fn looks_like_windows_abs_path(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() >= 4 && b[0].is_ascii_alphabetic() && b[1] == b':' && (b[2] == b'\\' || b[2] == b'/')
}

/// 从给定目录向上最多查找 10 层，寻找最近的开发项目根
pub fn find_project_root(start: &Path) -> Option<PathBuf> {
    let mut cur = if start.is_file() {
        start.parent()?
    } else {
        start
    };

    for _ in 0..10 {
        if is_generic_dir(&cur.to_string_lossy()) {
            return None;
        }
        for marker in PROJECT_MARKERS {
            if cur.join(marker).exists() {
                return Some(cur.to_path_buf());
            }
        }
        match cur.parent() {
            Some(parent) if parent != cur => cur = parent,
            _ => break,
        }
    }
    None
}

/// 快速读取 Git 当前分支（兼容普通仓库与 Git worktree，不 spawn git 进程）
pub fn read_git_branch(start: &Path) -> (Option<String>, bool) {
    let mut cur = start;
    for _ in 0..10 {
        let dot_git = cur.join(".git");
        if dot_git.is_dir() {
            let branch = parse_git_head_file(&dot_git.join("HEAD"));
            return (branch, false);
        } else if dot_git.is_file() {
            if let Ok(content) = fs::read_to_string(&dot_git) {
                if let Some(rest) = content.trim().strip_prefix("gitdir:") {
                    let gitdir_raw = rest.trim();
                    let gitdir = if Path::new(gitdir_raw).is_absolute() {
                        PathBuf::from(gitdir_raw)
                    } else {
                        cur.join(gitdir_raw)
                    };
                    let branch = parse_git_head_file(&gitdir.join("HEAD"));
                    return (branch, true);
                }
            }
            return (None, true);
        }
        match cur.parent() {
            Some(parent) if parent != cur => cur = parent,
            _ => break,
        }
    }
    (None, false)
}

fn parse_git_head_file(head_path: &Path) -> Option<String> {
    let content = fs::read_to_string(head_path).ok()?;
    let trimmed = content.trim();
    if let Some(r) = trimmed.strip_prefix("ref: refs/heads/") {
        Some(r.to_string())
    } else if let Some(r) = trimmed.strip_prefix("ref: ") {
        Some(r.to_string())
    } else if trimmed.len() >= 7 {
        Some(format!("detached@{}", &trimmed[..7]))
    } else {
        None
    }
}

/// 识别运行时和框架特征
pub fn detect_runtime_and_framework(
    name: &str,
    cmd: &str,
) -> (String, Option<String>, Option<String>) {
    let n = name.to_ascii_lowercase();
    let c = cmd.to_ascii_lowercase();

    let runtime = if n.contains("node") {
        "node"
    } else if n.contains("bun") {
        "bun"
    } else if n.contains("deno") {
        "deno"
    } else if n.contains("python") || n.contains("uvicorn") || n.contains("gunicorn") {
        "python"
    } else if n.contains("docker") || n.contains("wslrelay") || n.contains("vpnkit") {
        "docker/wsl"
    } else if n.contains("java") {
        "java"
    } else if n.contains("dotnet") {
        "dotnet"
    } else if n.contains("go") || n.contains("air") {
        "go"
    } else if n.contains("cargo") || n.contains("rustc") {
        "rust"
    } else if n.contains("nginx") {
        "nginx"
    } else if n.contains("postgres")
        || n.contains("mysqld")
        || n.contains("redis")
        || n.contains("mongod")
    {
        "database"
    } else {
        n.trim_end_matches(".exe")
    }
    .to_string();

    let framework = if c.contains("vite") {
        Some("Vite".to_string())
    } else if c.contains("next") {
        Some("Next.js".to_string())
    } else if c.contains("nuxt") {
        Some("Nuxt".to_string())
    } else if c.contains("webpack") {
        Some("Webpack".to_string())
    } else if c.contains("uvicorn") {
        Some("Uvicorn/FastAPI".to_string())
    } else if c.contains("gunicorn") {
        Some("Gunicorn".to_string())
    } else if c.contains("flask") {
        Some("Flask".to_string())
    } else if c.contains("manage.py runserver") || c.contains("django") {
        Some("Django".to_string())
    } else if c.contains("nest") {
        Some("NestJS".to_string())
    } else if c.contains("storybook") {
        Some("Storybook".to_string())
    } else if c.contains("jupyter") {
        Some("Jupyter".to_string())
    } else if c.contains("mcp") || c.contains(".dsh-baton") {
        Some("MCP Server".to_string())
    } else {
        None
    };

    let launch_hint = if c.contains("vite") && c.contains("dev") {
        Some("vite dev".to_string())
    } else if c.contains("npm-cli.js") && c.contains("run dev") {
        Some("npm run dev".to_string())
    } else if c.contains("pnpm") && c.contains("dev") {
        Some("pnpm dev".to_string())
    } else if c.contains("uvicorn") {
        Some("uvicorn".to_string())
    } else if c.contains("runserver") {
        Some("django runserver".to_string())
    } else {
        None
    };

    (runtime, framework, launch_hint)
}

/// 综合 CWD 与命令行路径，推断一个进程的项目归属与 Git 分支
pub fn attribute_process(proc_info: &ProcessBrief) -> ProjectAttribution {
    let (runtime, framework, launch_hint) =
        detect_runtime_and_framework(&proc_info.name, &proc_info.cmd);

    let mut project_root: Option<PathBuf> = None;

    // 1. 优先尝试从命令行提取具体工程路径（对 vite/python venv 等更精准）
    for cand in extract_candidate_paths_from_cmd(&proc_info.cmd) {
        if let Some(root) = find_project_root(&cand) {
            project_root = Some(root);
            break;
        }
    }

    // 2. 退回到 CWD
    if project_root.is_none() {
        if let Some(cwd) = &proc_info.cwd {
            if !cwd.is_empty() && !is_generic_dir(cwd) {
                let p = strip_internal_suffix(cwd);
                project_root = find_project_root(&p).or(Some(p));
            }
        }
    }

    let (git_branch, is_worktree) = if let Some(ref root) = project_root {
        read_git_branch(root)
    } else {
        (None, false)
    };

    let project_name = project_root
        .as_ref()
        .and_then(|r| r.file_name().map(|n| n.to_string_lossy().into_owned()));

    ProjectAttribution {
        project_name,
        project_root: project_root.map(|r| r.to_string_lossy().into_owned()),
        git_branch,
        is_worktree,
        runtime,
        framework,
        launch_hint,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn extracts_quoted_path_with_spaces_and_strips_node_modules() {
        let cmd = r#""node"   "D:\Sample projects\demo\apps\admin-web\node_modules\.bin\\..\vite\bin\vite.js" --host 127.0.0.1 --port 3000"#;
        let paths = extract_candidate_paths_from_cmd(cmd);
        assert!(!paths.is_empty());
        assert_eq!(
            paths[0].to_string_lossy().to_ascii_lowercase(),
            r"d:\sample projects\demo\apps\admin-web"
        );
    }

    #[test]
    fn truncated_quotes_terminate_and_keep_only_complete_paths() {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            for s in ["\"", "node \"D:\\Sample projects", "中文\""] {
                assert!(extract_candidate_paths_from_cmd(s).is_empty());
            }
            tx.send(extract_candidate_paths_from_cmd(r#"D:\demo\a.js "broken"#))
                .unwrap();
        });
        assert_eq!(
            rx.recv_timeout(std::time::Duration::from_secs(2)).unwrap(),
            [PathBuf::from(r"D:\demo\a.js")]
        );
    }

    #[test]
    fn reads_normal_and_worktree_git_head() {
        let nonce = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let base = std::env::temp_dir().join(format!("radar_git_test_{nonce}"));
        let repo = base.join("repo");
        fs::create_dir_all(repo.join(".git")).unwrap();
        fs::write(
            repo.join(".git").join("HEAD"),
            "ref: refs/heads/feat/radar\n",
        )
        .unwrap();

        let (br, is_wt) = read_git_branch(&repo);
        assert_eq!(br.as_deref(), Some("feat/radar"));
        assert!(!is_wt);

        // Worktree 测试
        let wt = base.join("wt");
        let wt_gitdir = base.join("wt_git");
        fs::create_dir_all(&wt).unwrap();
        fs::create_dir_all(&wt_gitdir).unwrap();
        fs::write(wt_gitdir.join("HEAD"), "ref: refs/heads/fix/mcp-leak\n").unwrap();
        fs::write(
            wt.join(".git"),
            format!("gitdir: {}\n", wt_gitdir.to_string_lossy()),
        )
        .unwrap();

        let (br2, is_wt2) = read_git_branch(&wt);
        assert_eq!(br2.as_deref(), Some("fix/mcp-leak"));
        assert!(is_wt2);

        let _ = fs::remove_dir_all(&base);
    }
}
