#!/usr/bin/env bash
# Push a patchset as an installable openpilot branch.
#
# Usage: nix run .#deploy-<patchset> [-- --dry-run]
#        nix run .#deploy-nix-<patchset> [-- --dry-run]   (the Nix build, openpilot/deploy/nix-branch)
#        nix run .#deploy-os-<patchset> [-- --dry-run]    (the Nix build and the NixOS image, os/image/manifest.nix)
#
# Source branch (default):
# 1. Each changed submodule: commit the patched tree to <fork>/<repo>, branch nixpilot/<patchset>.
# 2. openpilot: commit the patched tree, with the submodule gitlinks, to <fork>/openpilot, branch <patchset>.
#
# --tree DIR --branch NAME: commit DIR (a prebuilt tree, no submodules) as branch NAME instead. With
# --closure PATH --cache URL: push the runtime closure to the binary cache (cachix for https://<name>.cachix.org,
# else nix copy). With --release DIR --tag TAG: upload the .img.xz files of DIR to the GitHub release TAG of the
# fork's openpilot (the URLs of its agnos.json).
#
# The commit tree is exactly the Nix output. The parents are the current branch head (so the branch
# only moves forward, no force push) and the upstream base commit. Install on the device with
# installer.comma.ai/<fork>/<patchset>.
set -euo pipefail

manifest=$1
shift
dry_run=0
tree="" tree_branch="" closure="" closure_cache="" release="" tag=""
while [ $# -gt 0 ]; do
  case "$1" in
  --dry-run) dry_run=1 ;;
  --tree)
    tree=$2
    shift
    ;;
  --branch)
    tree_branch=$2
    shift
    ;;
  --closure)
    closure=$2
    shift
    ;;
  --cache)
    closure_cache=$2
    shift
    ;;
  --release)
    release=$2
    shift
    ;;
  --tag)
    tag=$2
    shift
    ;;
  *)
    echo "unknown option $1" >&2
    exit 1
    ;;
  esac
  shift
done

cache="${XDG_CACHE_HOME:-$HOME/.cache}/nixpilot"
m() { jq -r "$@" "$manifest"; }

patchset=$(m .patchset)
export GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-$(git config --global user.name || echo nixpilot)}"
export GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-$(git config --global user.email || echo nixpilot@localhost)}"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

# commit_tree <name> <tree-dir> <base-rev> <upstream-url> <fork> <branch> [<gitlink-path> <rev>]...
# Prints the commit. Reuses the branch head if its tree is already the same.
commit_tree() {
  local name=$1 tree=$2 base=$3 upstream=$4 fork=$5 branch=$6
  shift 6
  export GIT_DIR="$cache/$name.git"
  [ -d "$GIT_DIR" ] || git init -q --bare "$GIT_DIR"

  git fetch -q --depth=1 "$upstream" "$base"
  local head=""
  if git fetch -q --depth=2 "https://$fork.git" "refs/heads/$branch" 2>/dev/null; then
    head=$(git rev-parse FETCH_HEAD)
  fi

  local index
  index=$(mktemp -u)
  GIT_INDEX_FILE=$index git read-tree --empty
  # -f: add files that .gitignore lists, the tree is exactly the tracked files
  GIT_INDEX_FILE=$index GIT_WORK_TREE=$tree git add -A -f .
  while [ $# -gt 0 ]; do
    GIT_INDEX_FILE=$index git update-index --add --cacheinfo "160000,$2,$1"
    shift 2
  done
  local t
  t=$(GIT_INDEX_FILE=$index git write-tree)
  rm -f "$index"

  if [ -n "$head" ] && [ "$(git rev-parse "$head^{tree}")" = "$t" ]; then
    echo "$head"
    return
  fi

  local parents=()
  if [ -n "$head" ]; then
    parents+=(-p "$head")
    # also the base commit, if the branch head was not built on it
    if ! git rev-list --parents -n1 "$head" | tr ' ' '\n' | tail -n +2 | grep -qx "$base" &&
      [ "$(git log -1 --format='%(trailers:key=Nixpilot-Base,valueonly)' "$head" | tr -d '[:space:]')" != "$base" ]; then
      parents+=(-p "$base")
    fi
  else
    parents+=(-p "$base")
  fi
  git commit-tree "$t" "${parents[@]}" -m "nixpilot: patchset $patchset" -m "Nixpilot-Base: $base"
}

push() {
  local name=$1 commit=$2 fork=$3 branch=$4
  export GIT_DIR="$cache/$name.git"
  if [ "$dry_run" = 1 ]; then
    echo "  dry run: not pushed"
  else
    # ssh for push, the device fetches with https
    git push -q "git@${fork%%/*}:${fork#*/}.git" "$commit:refs/heads/$branch"
    echo "  pushed $fork $branch"
  fi
}

mkdir -p "$cache"
op_rev=$(m .openpilot.rev)
op_fork=$(m .openpilot.fork)
branch=$(m .branch)
if [ "$op_fork" = "null" ]; then
  echo "patchset $patchset has no fork set" >&2
  exit 1
fi

if [ -n "$tree" ]; then
  op_git="$cache/openpilot.git"
  [ -d "$op_git" ] || git init -q --bare "$op_git"
  echo "openpilot ($tree_branch, prebuilt tree $tree):"
  commit=$(commit_tree openpilot "$tree" "$op_rev" "$(m .openpilot.upstream)" "$op_fork" "$tree_branch")
  echo "  $commit"
  if [ -n "$closure" ]; then
    echo "runtime closure $closure -> $closure_cache"
    if [ "$dry_run" = 1 ]; then
      echo "  dry run: not pushed"
    elif [[ $closure_cache =~ ^https://([a-z0-9-]+)\.cachix\.org$ ]]; then
      cachix push "${BASH_REMATCH[1]}" "$closure"
    else
      nix copy --to "$closure_cache" "$closure"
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
  echo "Install URL: installer.comma.ai/$(echo "${op_fork#github.com/}" | cut -d/ -f1)/$tree_branch"
  exit 0
fi

# The submodule pins must be the gitlinks of the openpilot base commit
op_git="$cache/openpilot.git"
[ -d "$op_git" ] || git init -q --bare "$op_git"
git --git-dir="$op_git" fetch -q --depth=1 "$(m .openpilot.upstream)" "$op_rev"
gitlinks=()
while read -r name path rev modified tree upstream fork; do
  pinned=$(git --git-dir="$op_git" ls-tree "$op_rev" "$path" | awk '{print $3}')
  if [ "$pinned" != "$rev" ]; then
    echo "error: input $name is $rev, openpilot $op_rev pins $pinned. Run scripts/sync-pins." >&2
    exit 1
  fi
  if [ "$modified" = "true" ]; then
    echo "$name: changed"
    commit=$(commit_tree "$name" "$tree" "$rev" "$upstream" "$fork" "nixpilot/$patchset")
    export GIT_DIR="$cache/$name.git"
    echo "  $commit ($(git diff --shortstat "$rev" "$commit"))"
    push "$name" "$commit" "$fork" "nixpilot/$patchset"
    gitlinks+=("$path" "$commit")
  else
    gitlinks+=("$path" "$rev")
  fi
done < <(m '.submodules[] | "\(.name) \(.path) \(.rev) \(.modified) \(.tree) \(.upstream) \(.fork)"')

echo "openpilot:"
commit=$(commit_tree openpilot "$(m .openpilot.tree)" "$op_rev" "$(m .openpilot.upstream)" "$op_fork" "$branch" "${gitlinks[@]}")
export GIT_DIR="$cache/openpilot.git"
echo "  $commit, changes against upstream $op_rev:"
git diff --stat "$op_rev" "$commit" | sed 's/^/    /'
push openpilot "$commit" "$op_fork" "$branch"

echo
echo "Install URL: installer.comma.ai/${op_fork#github.com/}" | sed "s|/openpilot\$|/$branch|"
