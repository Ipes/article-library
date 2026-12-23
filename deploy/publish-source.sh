#!/bin/sh
# Copies the committed source (HEAD) into a checkout of the public repository and commits it there,
# without the history and without the files marked export-ignore in .gitattributes. Look at it, then push:
#   deploy/publish-source.sh ../article-library-public
set -eu
dest=$(cd "${1:?Give the folder with the checkout of the public repository}" && pwd)
cd "$(dirname "$0")/.."
if [ ! -d "$dest/.git" ] || [ "$dest" = "$PWD" ]; then
  echo "$dest is not a separate git checkout" >&2
  exit 1
fi
version=$(git rev-parse --short HEAD)
git -C "$dest" rm -rq --ignore-unmatch .
git archive HEAD | tar -x -C "$dest"
git -C "$dest" add -A
if git -C "$dest" diff --cached --quiet; then
  echo "Nothing changed."
  exit 0
fi
git -C "$dest" commit -q -m "Source of version $version"
git -C "$dest" show --stat --format='%h by %an <%ae>: %s' HEAD | sed -n '1p;$p'
echo "Committed in $dest. Check it (also the name and address on the commit), then push it."
