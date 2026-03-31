import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import webbrowser
from pathlib import Path
from tkinter import Tk, filedialog, simpledialog, messagebox


# =======================================
# Script configuration
# =======================================

GIT_REMOTE_URL = "https://gitlab.com/mycompany-group2105712/mygit.git"
GITLAB_PROJECT_PATH = "mycompany-group2105712/mygit"
GITLAB_BASE_URL = "https://gitlab.com"

DEFAULT_SOURCE_BRANCH = "import-package"
DEFAULT_TARGET_BRANCH = "dev"

GIT_AUTHOR_NAME = "Auto Import Script"
GIT_AUTHOR_EMAIL = "auto-import@example.com"

GIT_AUTH_MAX_RETRIES = 3
PACKAGING_LOG_FILENAME = "packaging_log.txt"

# Ignore paths per packaged repository.
# These paths are relative to the target path taken from packaging_log.txt.
REPOSITORY_IGNORE_PATHS = {

}


# =======================================
# Helpers
# =======================================

def log(message: str) -> None:
    print(f"\n[INFO] {message}")


def die(message: str) -> None:
    print(f"\nERROR: {message}", file=sys.stderr)
    sys.exit(1)


def run_cmd(cmd, cwd=None, check=True, capture_output=True):
    log("Running: " + " ".join(map(str, cmd)))
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        capture_output=capture_output,
    )

    if capture_output and result.stdout and result.stdout.strip():
        print(result.stdout.strip())

    if result.returncode != 0 and check:
        if capture_output and result.stderr and result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)
        die(f"Command failed with exit code {result.returncode}")

    return result


def run_git_cmd_with_retry(cmd, cwd=None, capture_output=True, purpose="Git operation"):
    for attempt in range(1, GIT_AUTH_MAX_RETRIES + 1):
        result = run_cmd(cmd, cwd=cwd, check=False, capture_output=capture_output)

        if result.returncode == 0:
            return result

        if attempt < GIT_AUTH_MAX_RETRIES:
            root = Tk()
            root.withdraw()
            retry = messagebox.askretrycancel(
                "Git authentication",
                f"{purpose} failed.\n\nPlease complete login if prompted and retry."
            )
            root.destroy()

            if not retry:
                die("Operation cancelled.")
        else:
            die(f"{purpose} failed after retries.")


def select_tar_file() -> Path:
    root = Tk()
    root.withdraw()
    file_path = filedialog.askopenfilename(
        title="Select package bundle",
        filetypes=[("Tar files", "*.tar.gz *.tgz")]
    )
    root.destroy()

    if not file_path:
        die("No file selected")

    return Path(file_path).resolve()


def ask_text(title, prompt, default=""):
    root = Tk()
    root.withdraw()
    val = simpledialog.askstring(title, prompt, initialvalue=default)
    root.destroy()

    if val is None:
        die("Cancelled")

    return val.strip()


def ask_target_branch(branches, default_branch):
    max_display = 20
    display = branches[:max_display]

    text = "\n".join(display)
    if len(branches) > max_display:
        text += "\n...\n(more branches not shown)"

    while True:
        val = ask_text(
            "Select target branch",
            f"Branches:\n\n{text}\n\nEnter target [{default_branch}]:",
            default_branch
        )

        val = val or default_branch

        if val in branches:
            return val

        root = Tk()
        root.withdraw()
        messagebox.showerror("Error", f"Branch '{val}' does not exist")
        root.destroy()


def get_remote_branches():
    result = run_git_cmd_with_retry(
        ["git", "ls-remote", "--heads", GIT_REMOTE_URL],
        purpose="Fetching branches"
    )

    branches = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            branches.append(parts[1].replace("refs/heads/", ""))

    return sorted(set(branches))


def get_unique_branch_name(name, branches):
    if name not in branches:
        return name

    i = 1
    while True:
        new = f"{name}-{i}"
        if new not in branches:
            return new
        i += 1


def extract_tar(tar_file: Path, dest: Path):
    with tarfile.open(tar_file, "r:*") as tar:
        for member in tar.getmembers():
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                die(f"Unsafe path found in archive: {member.name}")
        tar.extractall(dest)


def detect_content_dir(extract_dir: Path) -> Path:
    items = list(extract_dir.iterdir())
    if len(items) == 1 and items[0].is_dir():
        return items[0]
    return extract_dir


def validate_relative_path(rel_path: Path):
    if rel_path.is_absolute():
        die(f"Absolute path is not allowed: {rel_path}")
    if ".." in rel_path.parts:
        die(f"Parent traversal is not allowed: {rel_path}")


def normalize_target_path(path_text: str) -> Path:
    cleaned = path_text.strip()

    if cleaned in ("", ".", "./", "/"):
        return Path(".")

    if cleaned.startswith("./"):
        cleaned = cleaned[2:]

    rel_path = Path(cleaned)
    validate_relative_path(rel_path)
    return rel_path


def parse_packaging_log(packaging_log_path: Path):
    entries = []
    pattern = re.compile(r"^\s*-\s*([A-Za-z0-9._-]+)\s*:\s*(.+?)\s*$")

    content = packaging_log_path.read_text(encoding="utf-8", errors="replace")

    for line in content.splitlines():
        match = pattern.match(line)
        if not match:
            continue

        repo_name = match.group(1).strip()
        target_path_text = match.group(2).strip()
        target_rel_path = normalize_target_path(target_path_text)

        entries.append({
            "repo_name": repo_name,
            "target_rel_path": target_rel_path,
        })

    if not entries:
        die(
            f"No repository entries were found in {PACKAGING_LOG_FILENAME}. "
            f"Expected lines like: '- hub: .'"
        )

    return entries


def find_packaging_log(bundle_root: Path) -> Path:
    matches = list(bundle_root.rglob(PACKAGING_LOG_FILENAME))
    if not matches:
        die(f"Could not find {PACKAGING_LOG_FILENAME} in extracted bundle")
    return matches[0]


def find_repository_archive(bundle_root: Path, repo_name: str) -> Path:
    expected_name = f"{repo_name}-release.tar.gz"
    matches = list(bundle_root.rglob(expected_name))

    if not matches:
        die(f"Could not find archive for repository '{repo_name}' ({expected_name})")

    return matches[0]


def copy_path(src: Path, dst: Path):
    if src.is_dir():
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def remove_path(path: Path):
    if not path.exists():
        return

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def snapshot_ignore_paths(base_dir: Path, ignore_paths, backup_root: Path):
    for rel in ignore_paths:
        rel_path = Path(rel)
        validate_relative_path(rel_path)

        src = base_dir / rel_path
        if src.exists():
            dst = backup_root / rel_path
            log(f"Backing up ignored path: {rel_path}")
            copy_path(src, dst)


def clear_target_dir(target_dir: Path, preserve_git: bool):
    target_dir.mkdir(parents=True, exist_ok=True)

    for item in target_dir.iterdir():
        if preserve_git and item.name == ".git":
            continue
        remove_path(item)


def copy_directory_contents(src_root: Path, dst_root: Path):
    dst_root.mkdir(parents=True, exist_ok=True)

    for item in src_root.iterdir():
        if item.name == ".git":
            continue

        target = dst_root / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def restore_ignore_paths(base_dir: Path, ignore_paths, backup_root: Path):
    for rel in ignore_paths:
        rel_path = Path(rel)
        validate_relative_path(rel_path)

        backup_path = backup_root / rel_path
        target_path = base_dir / rel_path

        if backup_path.exists():
            log(f"Restoring ignored path: {rel_path}")
            if target_path.exists():
                remove_path(target_path)
            copy_path(backup_path, target_path)
        elif target_path.exists():
            log(f"Removing ignored imported path: {rel_path}")
            remove_path(target_path)


def apply_repository_override(
    repo_clone_root: Path,
    target_rel_path: Path,
    source_content_dir: Path,
    ignore_paths,
):
    target_abs_dir = repo_clone_root if target_rel_path == Path(".") else repo_clone_root / target_rel_path
    preserve_git = target_rel_path == Path(".")

    with tempfile.TemporaryDirectory() as backup_tmp:
        backup_root = Path(backup_tmp)

        snapshot_ignore_paths(target_abs_dir, ignore_paths, backup_root)
        clear_target_dir(target_abs_dir, preserve_git=preserve_git)
        copy_directory_contents(source_content_dir, target_abs_dir)
        restore_ignore_paths(target_abs_dir, ignore_paths, backup_root)


def build_merge_request_url(project_path: str, source_branch: str, target_branch: str, title: str) -> str:
    return (
        f"{GITLAB_BASE_URL}/{project_path}/-/merge_requests/new?"
        f"merge_request[source_branch]={urllib.parse.quote(source_branch)}&"
        f"merge_request[target_branch]={urllib.parse.quote(target_branch)}&"
        f"merge_request[title]={urllib.parse.quote(title)}"
    )


def main():
    tar_file = select_tar_file()

    branches = get_remote_branches()
    target_branch = ask_target_branch(branches, DEFAULT_TARGET_BRANCH)

    requested_source = ask_text(
        "Source branch",
        "Enter source branch:",
        DEFAULT_SOURCE_BRANCH
    )

    source_branch = get_unique_branch_name(requested_source, branches)

    if source_branch != requested_source:
        root = Tk()
        root.withdraw()
        messagebox.showinfo(
            "Branch updated",
            f"Using '{source_branch}' instead (already exists)"
        )
        root.destroy()

    title = ask_text(
        "MR title",
        "Enter MR title:",
        f"Import into {target_branch}"
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        bundle_extract_dir = tmp / "bundle_extract"
        repo_dir = tmp / "repo"

        bundle_extract_dir.mkdir()

        log("Extracting bundle...")
        extract_tar(tar_file, bundle_extract_dir)

        packaging_log_path = find_packaging_log(bundle_extract_dir)
        log(f"Using packaging log: {packaging_log_path}")

        packaging_entries = parse_packaging_log(packaging_log_path)

        log("Cloning...")
        run_git_cmd_with_retry(
            ["git", "clone", "--branch", target_branch, GIT_REMOTE_URL, str(repo_dir)],
            purpose="Clone"
        )

        run_cmd(["git", "checkout", "-b", source_branch], cwd=repo_dir)
        run_cmd(["git", "config", "user.name", GIT_AUTHOR_NAME], cwd=repo_dir)
        run_cmd(["git", "config", "user.email", GIT_AUTHOR_EMAIL], cwd=repo_dir)

        for entry in packaging_entries:
            repo_name = entry["repo_name"]
            target_rel_path = entry["target_rel_path"]

            archive_path = find_repository_archive(bundle_extract_dir, repo_name)

            log(f"Processing repository '{repo_name}' into '{target_rel_path}'")
            log(f"Using archive: {archive_path}")

            repo_extract_dir = tmp / f"extract_{repo_name}"
            repo_extract_dir.mkdir(parents=True, exist_ok=True)

            extract_tar(archive_path, repo_extract_dir)
            source_content_dir = detect_content_dir(repo_extract_dir)

            ignore_paths = REPOSITORY_IGNORE_PATHS.get(repo_name, [])
            log(f"Ignore paths for '{repo_name}': {ignore_paths}")

            apply_repository_override(
                repo_clone_root=repo_dir,
                target_rel_path=target_rel_path,
                source_content_dir=source_content_dir,
                ignore_paths=ignore_paths,
            )

        run_cmd(["git", "add", "-A"], cwd=repo_dir)

        diff = run_cmd(
            ["git", "diff", "--cached", "--quiet"],
            cwd=repo_dir,
            check=False
        )

        if diff.returncode == 0:
            root = Tk()
            root.withdraw()
            messagebox.showinfo("No changes", "Nothing to commit")
            root.destroy()
            return

        run_cmd(["git", "commit", "-m", "Import"], cwd=repo_dir)

        run_git_cmd_with_retry(
            ["git", "push", "-u", "origin", source_branch],
            cwd=repo_dir,
            purpose="Push"
        )

        url = build_merge_request_url(
            GITLAB_PROJECT_PATH,
            source_branch,
            target_branch,
            title,
        )

        webbrowser.open(url)

        root = Tk()
        root.withdraw()
        messagebox.showinfo("Done", f"MR opened:\n{url}")
        root.destroy()


if __name__ == "__main__":
    main()
