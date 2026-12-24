#!/usr/bin/env bash
# Push a patchset as an installable openpilot branch.
#
# Usage: nix run .#deploy-<patchset> [-- [--fork <owner>] --dry-run]
#        nix run .#deploy-nix-<patchset> [-- [--fork <owner>] [--cache <url>] --dry-run]
#        nix run .#deploy-os-<patchset> [-- [--fork <owner>] [--cache <url>] --dry-run]
#
# Source branch (Method 0, default):
# 1. Each changed submodule (for non-vendored patchsets): commit the patched tree to
#    <fork>/<repo>, branch nixpilot/<patchset>.
# 2. openpilot: commit the patched tree (with updated .gitmodules and submodule gitlinks)
#    to <fork>/openpilot, branch <patchset>.
#
# --tree DIR --branch NAME: commit DIR (a prebuilt tree, no submodules) as branch NAME instead.
#   With --closure PATH --cache URL: push the runtime closure to the binary cache
#   (cachix for https://<name>.cachix.org, else nix copy).
#   With --release DIR --tag TAG: upload the .img.xz files of DIR to the GitHub release TAG of
#   the fork's openpilot (the URLs of its agnos.json).
#
# Testing / offline flags (used by sandboxed Method 0 / Method 1 flake checks):
#   --fork <owner>                 Override GitHub owner (or local dir prefix with --local-target-dir)
#   --cache-dir <dir>              Override bare git cache directory
#   --local-upstream <name>=<path> Fetch base commit from local git repo instead of GitHub
#   --local-target-dir <dir>       Push branches to bare repos under <dir>/<repo>.git instead of GitHub
#
# The commit tree is exactly the Nix output. The parents are the current branch head (so the branch
# only moves forward, no force push) and the upstream base commit. Install on the device with
# installer.comma.ai/<fork>/<patchset>.
set -euo pipefail

manifest=$1
shift
dry_run=0
tree="" tree_branch="" closure="" closure_cache="" release="" tag=""
fork_override=""
cache="${XDG_CACHE_HOME:-$HOME/.cache}/nixpilot"
local_target_dir=""
declare -A local_upstreams=()

need_arg() {
  if [ "$2" -lt 2 ]; then
    echo "error: $1 requires an argument" >&2
    exit 2
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
  --dry-run) dry_run=1 ;;
  --fork)
    need_arg "$1" $#
    fork_override=$2
    shift
    ;;
  --tree)
    need_arg "$1" $#
    tree=$2
    shift
    ;;
  --branch)
    need_arg "$1" $#
    tree_branch=$2
    shift
    ;;
  --closure)
    need_arg "$1" $#
    closure=$2
    shift
    ;;
  --cache)
    need_arg "$1" $#
    closure_cache=$2
    shift
    ;;
  --release)
    need_arg "$1" $#
    release=$2
    shift
    ;;
  --tag)
    need_arg "$1" $#
    tag=$2
    shift
    ;;
  --cache-dir)
    need_arg "$1" $#
    cache=$2
    shift
    ;;
  --local-upstream)
    need_arg "$1" $#
    kv=$2
    local_upstreams["${kv%%=*}"]="${kv#*=}"
    shift
    ;;
  --local-target-dir)
    need_arg "$1" $#
    local_target_dir=$2
    shift
    ;;
  *)
    echo "unknown option $1" >&2
    exit 1
    ;;
  esac
  shift
done

m() { jq -r "$@" "$manifest"; }

patchset=$(m .patchset)
vendored=$(m '.vendored // false')
export GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-$(git config --global user.name 2>/dev/null || echo nixpilot)}"
export GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-$(git config --global user.email 2>/dev/null || echo nixpilot@localhost)}"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

resolve_upstream() {
  local name=$1 default_url=$2
  if [ -n "${local_upstreams[$name]+x}" ]; then
    echo "${local_upstreams[$name]}"
  else
    echo "$default_url"
  fi
}

push_url_for() {
  local fork=$1
  if [ -n "$local_target_dir" ]; then
    local repo="${fork##*/}"
    local dest="$local_target_dir/$repo.git"
    if [ ! -d "$dest" ]; then
      git init -q --bare "$dest"
      git --git-dir="$dest" config receive.shallowUpdate true
    fi
    echo "$dest"
  else
    echo "git@${fork%%/*}:${fork#*/}.git"
  fi
}

fetch_head_for() {
  local git_dir=$1 fork=$2 branch=$3
  if [ -n "$local_target_dir" ]; then
    local repo="${fork##*/}"
    local dest="$local_target_dir/$repo.git"
    if [ -d "$dest" ] && git --git-dir="$dest" show-ref --verify --quiet "refs/heads/$branch"; then
      git --git-dir="$git_dir" fetch -q --depth=2 "file://$dest" "refs/heads/$branch"
      git --git-dir="$git_dir" rev-parse FETCH_HEAD
    fi
  else
    if git --git-dir="$git_dir" fetch -q --depth=2 "https://$fork.git" "refs/heads/$branch" 2>/dev/null ||
      git --git-dir="$git_dir" fetch -q --depth=2 "git@${fork%%/*}:${fork#*/}.git" "refs/heads/$branch" 2>/dev/null; then
      git --git-dir="$git_dir" rev-parse FETCH_HEAD
    fi
  fi
}

# commit_tree <name> <tree-dir> <base-rev> <upstream-url> <fork> <branch> [<gitlink-path> <rev>]...
# Prints the commit. Reuses the branch head if its tree is already the same.
commit_tree() {
  local name=$1 tree=$2 base=$3 upstream=$4 fork=$5 branch=$6
  shift 6
  local fetch_upstream
  fetch_upstream=$(resolve_upstream "$name" "$upstream")
  local git_dir="$cache/$name.git"
  [ -d "$git_dir" ] || git init -q --bare "$git_dir"

  git --git-dir="$git_dir" fetch -q --depth=1 "$fetch_upstream" "$base"
  local head=""
  head=$(fetch_head_for "$git_dir" "$fork" "$branch" || true)

  local index_dir index
  index_dir=$(mktemp -d)
  index="$index_dir/index"
  GIT_INDEX_FILE="$index" git --git-dir="$git_dir" read-tree --empty
  # -f: add files that .gitignore lists, the tree is exactly the tracked files
  GIT_INDEX_FILE="$index" GIT_WORK_TREE="$tree" git --git-dir="$git_dir" add -A -f .
  while [ $# -gt 0 ]; do
    GIT_INDEX_FILE="$index" git --git-dir="$git_dir" update-index --add --cacheinfo "160000,$2,$1"
    shift 2
  done
  local t
  t=$(GIT_INDEX_FILE="$index" git --git-dir="$git_dir" write-tree)
  rm -rf "$index_dir"

  if [ -n "$head" ] && [ "$(git --git-dir="$git_dir" rev-parse "$head^{tree}")" = "$t" ]; then
    echo "$head"
    return
  fi

  local parents=()
  if [ -n "$head" ]; then
    parents+=(-p "$head")
    # also the base commit, if the branch head was not built on it
    if ! git --git-dir="$git_dir" rev-list --parents -n1 "$head" | tr ' ' '\n' | tail -n +2 | grep -qx "$base" &&
      [ "$(git --git-dir="$git_dir" log -1 --format='%(trailers:key=Nixpilot-Base,valueonly)' "$head" | tr -d '[:space:]')" != "$base" ]; then
      parents+=(-p "$base")
    fi
  else
    parents+=(-p "$base")
  fi
  git --git-dir="$git_dir" commit-tree "$t" "${parents[@]}" -m "nixpilot: patchset $patchset" -m "Nixpilot-Base: $base"
}

push() {
  local name=$1 commit=$2 fork=$3 branch=$4
  local git_dir="$cache/$name.git"
  if [ "$dry_run" = 1 ]; then
    echo "  dry run: not pushed"
  else
    local remote
    remote=$(push_url_for "$fork")
    git --git-dir="$git_dir" push -q "$remote" "$commit:refs/heads/$branch"
    echo "  pushed $fork $branch"
  fi
}

mkdir -p "$cache"
op_rev=$(m .openpilot.rev)
op_fork=$(m .openpilot.fork)
if [ -n "$fork_override" ]; then
  op_fork="github.com/$fork_override/openpilot"
fi
branch=$(m .branch)
if [ "$op_fork" = "null" ] || [ -z "$op_fork" ]; then
  echo "error: patchset $patchset has no default fork; pass --fork <github-owner>" >&2
  exit 1
fi
fork_owner=$(echo "${op_fork#github.com/}" | cut -d/ -f1)

if [ -n "$tree" ]; then
  op_git="$cache/openpilot.git"
  [ -d "$op_git" ] || git init -q --bare "$op_git"
  echo "openpilot ($tree_branch, prebuilt tree $tree):"
  commit=$(commit_tree openpilot "$tree" "$op_rev" "$(m .openpilot.upstream)" "$op_fork" "$tree_branch")
  echo "  $commit"
  if [ -n "$closure" ]; then
    if [ -z "$closure_cache" ]; then
      closure_cache="https://${fork_owner,,}.cachix.org"
    fi
    echo "runtime closure $closure -> $closure_cache"
    if [ "$dry_run" = 1 ]; then
      echo "  dry run: not pushed"
    elif [[ $closure_cache =~ ^https://([a-z0-9-]+)\.cachix\.org$ ]]; then
      cachix push "${BASH_REMATCH[1]}" "$closure"
    else
      nix --extra-experimental-features nix-command copy --no-check-sigs --to "$closure_cache" "$closure"
    fi
  fi
  if [ -n "$release" ]; then
    echo "OS images of $release -> release $tag of $op_fork"
    if [ "$dry_run" = 1 ]; then
      echo "  dry run: not uploaded"
    else
      gh release view "$tag" -R "${op_fork#github.com/}" >/dev/null 2>&1 ||
        gh release create "$tag" -R "${op_fork#github.com/}" --title "$tag" --notes "NixOS image for nixpilot $patchset"
      gh release upload "$tag" -R "${op_fork#github.com/}" --clobber "$release"/*.img.xz
    fi
  fi
  # the closure and the images first: the device must find them when it gets the branch
  push openpilot "$commit" "$op_fork" "$tree_branch"
  echo
  echo "Install URL: installer.comma.ai/$fork_owner/$tree_branch"
  exit 0
fi

# Method (0): source branch.
# Non-vendored patchsets verify submodule gitlinks against the openpilot base commit and rewrite
# .gitmodules for modified submodules when --fork overrides the owner (or local targets are used).
op_git="$cache/openpilot.git"
[ -d "$op_git" ] || git init -q --bare "$op_git"
op_upstream=$(resolve_upstream openpilot "$(m .openpilot.upstream)")
git --git-dir="$op_git" fetch -q --depth=1 "$op_upstream" "$op_rev"

gitlinks=()
op_tree_src=$(m .openpilot.tree)
work_tree=""
cleanup() {
  if [ -n "$work_tree" ]; then
    rm -rf "$work_tree"
  fi
}
trap cleanup EXIT

if [ "$vendored" != "true" ]; then
  need_gitmodules_rewrite=0
  if [ -n "$fork_override" ] || [ -n "$local_target_dir" ]; then
    need_gitmodules_rewrite=1
  fi
  if [ "$need_gitmodules_rewrite" = 1 ] && [ -f "$op_tree_src/.gitmodules" ]; then
    work_tree=$(mktemp -d)
    cp -a "$op_tree_src/." "$work_tree/"
    chmod -R u+w "$work_tree"
    op_tree_src="$work_tree"
  fi

  while IFS=$'\t' read -r name submodule path repo_name rev modified sub_tree upstream sub_fork; do
    pinned=$(git --git-dir="$op_git" ls-tree "$op_rev" "$path" | awk '$2 == "commit" { print $3 }')
    if [ "$pinned" != "$rev" ]; then
      echo "error: input $name is $rev, openpilot $op_rev pins ${pinned:-<missing>}. Run scripts/sync-pins." >&2
      exit 1
    fi
    if [ "$modified" = "true" ]; then
      if [ -n "$fork_override" ] || [ "$sub_fork" = "null" ] || [ -z "$sub_fork" ]; then
        sub_fork="github.com/$fork_owner/$repo_name"
      fi
      echo "$name: changed"
      commit=$(commit_tree "$name" "$sub_tree" "$rev" "$upstream" "$sub_fork" "nixpilot/$patchset")
      echo "  $commit ($(git --git-dir="$cache/$name.git" diff --shortstat "$rev" "$commit"))"
      push "$name" "$commit" "$sub_fork" "nixpilot/$patchset"
      gitlinks+=("$path" "$commit")
      if [ -n "$work_tree" ] && [ -f "$work_tree/.gitmodules" ] && [ "$submodule" != "null" ]; then
        if [ -n "$local_target_dir" ]; then
          sub_url=$(push_url_for "$sub_fork")
        else
          sub_url="https://$sub_fork.git"
        fi
        git config -f "$work_tree/.gitmodules" "submodule.$submodule.url" "$sub_url"
      fi
    else
      gitlinks+=("$path" "$rev")
      if [ -n "$work_tree" ] && [ -f "$work_tree/.gitmodules" ] && [ "$submodule" != "null" ] && [ -n "${local_upstreams[$name]+x}" ]; then
        git config -f "$work_tree/.gitmodules" "submodule.$submodule.url" "${local_upstreams[$name]}"
      fi
    fi
  done < <(m '.submodules[] | [(.name), (.submodule // "null"), (.path), (.repoName // .name), (.rev), (.modified | tostring), (.tree // "null"), (.upstream), (.fork // "null")] | @tsv')
fi

echo "openpilot:"
commit=$(commit_tree openpilot "$op_tree_src" "$op_rev" "$(m .openpilot.upstream)" "$op_fork" "$branch" "${gitlinks[@]}")
echo "  $commit, changes against upstream $op_rev:"
git --git-dir="$cache/openpilot.git" diff --stat "$op_rev" "$commit" | sed 's/^/    /'
push openpilot "$commit" "$op_fork" "$branch"

echo
echo "Install URL: installer.comma.ai/$fork_owner/$branch"
