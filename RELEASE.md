# Release LearnWithAI

Use PowerShell from the Git checkout. The package requires Python 3.11 or later. The commands below use 3.13, uv, and the GitHub CLI for the optional publishing step.

## 1. Prepare the version

Open pyproject.toml and set the desired [project] version. For a new release, replace 0.1.0 below with that version. Check that the tag and output directory are unused.

~~~powershell
$version = '0.1.0'
$tag = "v$version"
$releaseDir = Join-Path 'dist' $version
git status --short
git tag --list $tag
git remote -v
~~~

## 2. Install development dependencies and test

~~~powershell
uv venv .venv-release --python 3.13
$devPython = '.\.venv-release\Scripts\python.exe'
uv pip install --python $devPython -e '.[retrieval,test]'
& $devPython -m pytest -q
~~~

If you changed the browser rendering bundle, rebuild it with npm ci followed by npm run build. Commit the updated bundle and its notices. Wheel users use those bundled files and can start the app without Node.

## 3. Review and commit

Review the staged paths before committing. Keep local data, configuration, notes, test exports, model weights, and books outside the release.

~~~powershell
git add -- .gitattributes .gitignore MANIFEST.in pyproject.toml README.md RELEASE.md RETRIEVAL.md CHUNKING_TUTORIAL.md Start.ps1 Setup-Retrieval.ps1 requirements.txt benchmark.py chunking_tutorial.py build.mjs render.js package.json package-lock.json test_study.py test_workspace.py test_portability.py test_streaming.py learnwithai
git diff --cached --check
git diff --cached --stat
git commit -m "Release LearnWithAI $version"
~~~

## 4. Build and check the distributions

~~~powershell
uv build --no-sources --out-dir $releaseDir
$wheel = Join-Path $releaseDir "learnwithai-$version-py3-none-any.whl"
$sdist = Join-Path $releaseDir "learnwithai-$version.tar.gz"
uvx twine check $wheel $sdist
~~~

## 5. Smoke-test from a clean wheel install

Start from a temporary directory so Python imports the wheel from site-packages. Put all smoke test data in that directory. While the server runs, open the URL shown below and create a test topic.

~~~powershell
$wheelPath = (Resolve-Path $wheel).Path
$smoke = Join-Path ([IO.Path]::GetTempPath()) ("learnwithai-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $smoke | Out-Null
uv venv (Join-Path $smoke 'venv') --python 3.13
$smokePython = Join-Path $smoke 'venv\Scripts\python.exe'
uv pip install --python $smokePython $wheelPath
Push-Location $smoke
try {
    @'
[paths]
data_dir = "./data"
[providers.codex]
enabled = false
[providers.claude]
enabled = false
[providers.llama]
enabled = false
'@ | Set-Content smoke.toml -Encoding utf8
    & $smokePython -m learnwithai --version
    & $smokePython -m learnwithai --config smoke.toml --port 8766
} finally {
    Pop-Location
}
~~~

Visit [127.0.0.1:8766](http://127.0.0.1:8766/). Verify the UI shows book excerpts and manual handoff. When finished, press Ctrl+C in the smoke-test terminal. Use this smoke test for the base wheel. For hybrid retrieval, repeat with the retrieval extra and the local embedding model files.

## 6. Tag and record checksums

~~~powershell
git tag -a $tag -m "LearnWithAI $version"
$checksums = Join-Path $releaseDir 'SHA256SUMS.txt'
Get-FileHash -Algorithm SHA256 -LiteralPath @($wheel, $sdist) |
    ForEach-Object { '{0}  {1}' -f $_.Hash.ToLowerInvariant(), (Split-Path $_.Path -Leaf) } |
    Set-Content -LiteralPath $checksums -Encoding ascii
~~~

The local release is now ready to share privately. The next step publishes to the remote repository.

## 7. Publish to GitHub when ready

Check that origin points to your intended repository and that you have permission to publish. Authenticate through gh auth login if needed. Use the local branch and tag as the publication sources.

~~~powershell
gh auth status
git push -u origin main
git push origin $tag
gh release create $tag $wheel $sdist $checksums --verify-tag --title "LearnWithAI $version"
~~~

Users can download the wheel from that GitHub release and install it with pip or uv. PyPI publishing is a separate workflow. [uv build documentation](https://docs.astral.sh/uv/guides/package/) · [GitHub release command](https://cli.github.com/manual/gh_release_create)
