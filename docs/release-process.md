# 版本发布流程（维护者 / Agent 操作手册）

> 本文档面向后续在全新对话中接手 `mcp-dbutils` 维护的 agent 和维护者，记录从"提交一个改动"到"发布到 PyPI"的完整流程、命令、仓库设置约束以及实际踩过的坑。
>
> 当前流程以 **2026-12-31 发布的 1.0.6 / 1.0.7** 为准，后续若仓库设置或配置文件变化，请同步更新本文档。

仓库：`donghao1393/mcp-dbutils`　默认分支：`main`　包名：`mcp-dbutils`　PyPI：<https://pypi.org/project/mcp-dbutils/>

## 0. 流程总览

```
issue → 新分支 → 实现/测试 → 双语 commit → PR
  → CI（Quality Assurance / Code Style）通过
  → squash 合并到 main
  → Release Please 自动创建/更新 release PR（release-please--branches--main）
  → 批准 bot CI（bot 创建的 PR 首次是 action_required）
  → squash 合并 release PR（chore(main): release X.Y.Z）
  → Release Please 创建 GitHub Release + tag vX.Y.Z
  → 同一 workflow 的 publish job：校验版本 → uv build → 上传 release 资产 → 发布 PyPI
```

安全类修复还需要额外走 Security Advisory 流程（见第 4 节）。

## 1. 仓库设置与约束（开始前必读）

### 1.1 合并方式：只允许 squash merge

仓库设置：`allow_squash_merge=true`，`allow_merge_commit=false`，`allow_rebase_merge=false`。

- `gh pr merge` 必须带 `--squash`，否则报 `Merge commits are not allowed on this repository.`
- squash 时 GitHub 默认用 PR 标题和 body 生成 commit message；为保留双语提交格式，使用 `--subject` + `--body-file`。
- `main` 当前没有 branch protection，但仍需等 CI 通过再合并。

### 1.2 GitHub Actions 权限：必须允许 Actions 创建 PR

`release-please-action` 使用 `GITHUB_TOKEN` 创建 release PR。仓库需要开启 **Settings → Actions → General → Workflow permissions → "Allow GitHub Actions to create and approve pull requests"**。

```fish
# 检查当前状态：需要 can_approve_pull_request_reviews=true
gh api repos/donghao1393/mcp-dbutils/actions/permissions/workflow

# 需要开启时（维护者执行）
gh api -X PUT repos/donghao1393/mcp-dbutils/actions/permissions/workflow \
  -F default_workflow_permissions=read \
  -F can_approve_pull_request_reviews=true
```

未开启时 `release-please` 会失败：`GitHub Actions is not permitted to create or approve pull requests.`。开启后 `gh run rerun <failed-run-id>` 即可。

### 1.3 `release-please-config.json`：`package-name` 必须为空字符串

```json
".": {
  "release-type": "python",
  "package-name": "",
  "changelog-path": "CHANGELOG.md"
}
```

配合 `"include-component-in-tag": false`，**`package-name` 必须保持 `""`，不要填回 `"mcp-dbutils"`**。

原因（release-please 17.3.0 的行为）：`include-component-in-tag: false` 时 `getComponent()` 返回空，创建 release PR 用空 component（标题 `chore: release main`、分支 `release-please--branches--main`）；但合并后解析 PR 时 `getBranchComponent()` 会回退到 `package-name`，导致 `PR component: undefined does not match configured component: mcp-dbutils`，并报 `There are untagged, merged release PRs outstanding - aborting`，不创建 release。Python 策略的版本更新读取 `pyproject.toml` 的 `project.name`，不依赖该字段。
- `release-please-config.json` 顶部配置了 `changelog-sections`，保留 Python 策略的默认分区并把 `docs` 设为 `hidden: true`：纯文档提交（如 `docs:` 或本手册的修改）不会触发版本 bump / release PR（历史曾因此产生 docs-only 候选 PR #141/#144）。不要删除该配置或取消 `docs` 的 hidden，除非确实想为文档发版。

### 1.4 当前 CI 与 secret

- `Quality Assurance`：pytest（带覆盖率 + coverage badge）、集成测试；`Code Style`：ruff（固定 0.17.5）。
- **SonarCloud 集成已移除**（PR #135）：不要再添加 `SONAR_TOKEN`、`sonar-project.properties` 或 SonarCloud job/docs；CI 中的 SonarCloud 报错属于历史遗留，忽略。
- 仓库 secret 仅 `GIST_SECRET`（更新 coverage badge 用）。
- `uv.lock` 被 `.gitignore` 忽略；依赖变更改 `pyproject.toml` 即可（本地 `uv add` 会更新本地 `uv.lock`，无需提交）。
- 本地工作区可能有未跟踪实验文件（如 `data/`、`docs/agent-evolution/`、`scripts/generate_industrial_data.py`、`test_db.sqlite`、`run_sonarqube_local.sh`、`sonar-project.local.properties`、`check_working_hours_commits.py`、`coverage.xml` 等）。**不要 `git add .`，只 add 明确文件；不要提交或清理这些文件。**

## 2. 日常改动流程（issue → 分支 → PR → 合并）

### 2.1 创建 issue

```fish
gh issue create --repo donghao1393/mcp-dbutils \
  --title "fix(scope): ..." \
  --body "背景、现象、验收标准、关联 issue/PR"
```

### 2.2 从 origin/main 建分支

```fish
git fetch origin
git switch -c <fix|feat|chore>/<short-name> origin/main
```

不要从落后的本地 `main` 拉分支，先 `git pull --ff-only origin main` 或直接基于 `origin/main` 创建。

### 2.3 开发与本地验证

```fish
# 单元测试 + 不需要 Docker 的测试
.venv/bin/python -m pytest tests/unit tests/test_write_operations.py -q
.venv/bin/python -m pytest tests/integration/test_mysql_config.py tests/integration/test_mysql_config_helpers.py -q

# ruff（CI 使用 0.17.5）
.venv/bin/ruff check src tests
```

- `tests/integration/` 里依赖 `mysql_db` / `postgres_db` / `mcp_config` fixture 的测试通过 `testcontainers` 起 MySQL/PostgreSQL 容器，**需要 Docker**；本地无 Docker 时这些测试由 CI 执行。不要在没有实际运行的情况下声称集成测试通过，需说明"集成测试在 CI 运行"。
- 涉及 MCP 工具/安全的改动，建议通过真实 MCP stdio 做 smoke test：`.venv/bin/mcp-dbutils --config <tmp-config.yaml>`，用 `mcp` Python SDK 的 `ClientSession` 调用 tool 验证行为与数据未被修改。
- 依赖变更：`uv add "<pkg>>=x,<y"`（修改 `pyproject.toml`，`uv.lock` 不跟踪）。可选依赖加在 `pyproject.toml` 对应位置（`dependencies` / `[project.optional-dependencies].test`）。

### 2.4 提交信息规范（强制）

所有提交采用双语段落格式：

```
fix(scope): English summary

English detailed description:
- First key point in English
- Second key point with accurate terminology

修复：中文摘要

中文详细描述：
一、第一点中文说明——与英文第一条逐条对应
二、第二点中文说明——与英文第二条逐条对应
```

- 英文 Conventional Commits 标题；类型与 scope 决定 release-please 是否发版：`fix` / `feat` / `perf` / `deps` / `revert` 等可见分区类型会触发版本 bump（`fix(ci)` 也会，因为类型是 `fix`）；`docs` 已通过 `changelog-sections` 设为 hidden，与 `chore` / `ci` / `test` / `build` / `style` / `refactor` 一样不触发 bump。
- 中文标题映射：`fix:` → `修复：`，`feat:` → `特性：`，`chore:` → `维护：`，`docs:` → `文档：`。
- 中英文条目数量对等、逐条对应。
- **禁止 `Co-Authored-By` 或任何 AI 署名**；提交前自查提交信息中不含 `Co-Authored-By`、`Claude`、`Anthropic` 等。
- `git add <specific files>`（不要 `git add .`）；`git commit -F /tmp/commit_msg.txt`；`git push -u origin <branch>`。
- 禁止 `git commit --amend`、`git push --force`、`git rebase`（除非用户明确要求）。

### 2.5 创建 PR 并等待 CI

```fish
gh pr create --repo donghao1393/mcp-dbutils \
  --base main --head <branch> \
  --title "fix(scope): ..." \
  --body "变更摘要...\n\nCloses #N"

gh pr checks <PR号> --repo donghao1393/mcp-dbutils
```

- PR body 用 `Closes #N` / `Fixes #N` 关联 issue（即使 squash 时自定义了 body，PR body 中的关联也会触发关闭；保险起见合并后确认 issue 状态）。
- 等待 `pytest`（约 3.5 分钟）与 `ruff` 均 `pass`；`mergeStateStatus` 为 `CLEAN`。

### 2.6 合并（squash）

```fish
# 取文件第 3 行起作为正文（去掉标题行），保留英文+中文详细描述
tail -n +3 /tmp/commit_msg.txt > /tmp/pr_body.txt

gh pr merge <PR号> --repo donghao1393/mcp-dbutils --squash \
  --subject "fix(scope): ..." \
  --body-file /tmp/pr_body.txt
```

验证：

```fish
gh pr view <PR号> --repo donghao1393/mcp-dbutils --json state,mergeCommit
```

## 3. 发布新版本（Release Please → PyPI）

触发条件：合入 main 的 `fix` / `feat` 等可发布提交会让 `Release Please` workflow（`.github/workflows/release.yml`，监听 `push: main`）创建或更新 release PR（`docs` / `chore` / `ci` 等 hidden 类型不会触发）。

### 3.1 找到/等待 release PR

```fish
gh pr list --repo donghao1393/mcp-dbutils --state open \
  --json number,title,headRefName \
  --jq '.[] | select(.headRefName | startswith("release-please")) | [.number,.title] | @tsv'
```

- 分支名固定为 `release-please--branches--main`，标题通常是 `chore: release main`，版本号写在 body 的 `<summary>` 里（如 `1.0.7`）。
- 检查 diff：只应改动 `.release-please-manifest.json`、`CHANGELOG.md`、`pyproject.toml`，版本号正确。
- **不要随意关闭 release PR**：关闭后只要仍有未发布的 `fix`/`feat` 提交，下一次 push 会重新创建（实例：#133 关闭后因 `fix(ci)` 未发布而在下次 push 变成 #136）。可以先留着，等下一次变更累计进去再发布。
- `docs` 提交已通过 `changelog-sections` 隐藏，不会触发版本候选；若误删该配置会恢复默认行为（Python 策略默认 `docs` 可见，会为纯文档提交开 patch 候选 PR，如历史 #141/#144）。
- release PR 上的 `autorelease: pending` 标签会在 release 真正创建后由 release-please 改为 `autorelease: tagged`；若手工创建 release，需要手动换标签，否则后续可能触发 `untagged, merged release PRs outstanding`。

### 3.2 批准 bot 创建的 CI 运行（`action_required`）

bot（`github-actions[bot]`）创建的 release PR 触发的 workflow 初始为 `action_required`，`gh pr checks` 可能显示没有检查，需要维护者批准：

```fish
gh run list --repo donghao1393/mcp-dbutils \
  --branch release-please--branches--main --limit 5 \
  --json databaseId,name,status,conclusion \
  --jq '.[] | [.databaseId,.name,.status,.conclusion] | @tsv'

# 对 Quality Assurance 与 Code Style 两个 run 执行
gh api -X POST repos/donghao1393/mcp-dbutils/actions/runs/<run_id>/approve
```

批准后等待 `pytest` / `ruff` 通过（`gh pr checks <release-pr>`），且 `mergeable: MERGEABLE`、`mergeStateStatus: CLEAN`。

### 3.3 发布：合并 release PR

```fish
gh pr merge <release-pr> --repo donghao1393/mcp-dbutils --squash \
  --subject "chore(main): release X.Y.Z"
```

合并会再次触发 main 的 `Release Please` workflow：

1. `release-please` job 检测到已合并的 release PR，创建 GitHub Release 与 tag `vX.Y.Z`（作者 `github-actions[bot]`），输出 `release_created=true`、`tag_name=vX.Y.Z`。
2. `publish` job（同一 workflow，`needs: release-please`）自动执行：
   - checkout tag；
   - 校验 tag 与 `pyproject.toml` 版本一致（`v${version}`）；
   - `uv build`；
   - `gh release upload <tag> dist/* --clobber`；
   - 通过 PyPI Trusted Publishing 发布。

### 3.4 验证发布结果

```fish
# 1) 找到本次 push 的 Release Please run 并确认两个 job 都 success
gh run list --repo donghao1393/mcp-dbutils --branch main --limit 5 \
  --json databaseId,name,status,conclusion \
  --jq '.[] | [.databaseId,.name,.status,.conclusion] | @tsv'
gh api repos/donghao1393/mcp-dbutils/actions/runs/<run_id>/jobs \
  --jq '.jobs[] | {name,status,conclusion}'   # release-please + publish 均为 success

# 2) Release 与资产
gh release view vX.Y.Z --repo donghao1393/mcp-dbutils \
  --json name,tagName,url,assets --jq '{name,tagName,url,assets:[.assets[].name]}'
# 预期包含 mcp_dbutils-X.Y.Z-py3-none-any.whl 与 mcp_dbutils-X.Y.Z.tar.gz

# 3) PyPI
curl -s https://pypi.org/pypi/mcp-dbutils/json | jq -r .info.version   # => X.Y.Z
```

发布后：为关联 issue 评论 release 链接并确认关闭；安全修复还需要按第 4 节发布安全公告。

## 4. 安全公告（Security Advisories）流程

当修复来自 GitHub Private Vulnerability Reporting（private advisory）时，使用如下 API 流程（全部由 `gh api` 完成）：

```fish
# 1) 接受为 draft（triage → draft）
gh api -X PATCH repos/donghao1393/mcp-dbutils/security-advisories/<GHSA_ID> \
  -f state=draft

# 2) 回复报告者（注意：advisory 发布后评论接口会关闭，所有留言必须在发布前完成）
jq -n --rawfile body /tmp/advisory_reply.txt '{body:$body}' | \
  gh api -X POST repos/donghao1393/mcp-dbutils/security-advisories/<GHSA_ID>/comments --input -

# 3) 请求 CVE（返回 HTTP 202 Accepted，cve_id 由 GitHub CNA 异步分配，可能停留在 null）
gh api -X POST repos/donghao1393/mcp-dbutils/security-advisories/<GHSA_ID>/cve

# 4) 补丁版本发布后：发布公告并填写 patched_versions
jq -n '{state:"published", vulnerabilities:[{
    package:{ecosystem:"pip", name:"mcp-dbutils"},
    vulnerable_version_range:"<= X.Y.Z",
    patched_versions:"A.B.C"
  }]}' | gh api -X PATCH repos/donghao1393/mcp-dbutils/security-advisories/<GHSA_ID> --input -
```

要点：

- 发布前确认 `credits` 包含报告者（`reporter`，可在 advisory API 返回中检查）。
- 发布（`state: published`）后不可再通过 API 评论（返回 422 `The advisory has been published, so comments are closed.`）。
- 发布公告应在补丁版本已发布到 PyPI 之后进行；公告中 `patched_versions` 填实际发布的版本。
- CVE 请求返回 202 后 `cve_id` 可能仍为 `null`，GitHub CNA 处理完成后会显示在公告上；可在 `gh api .../security-advisories` 中复查。

## 5. 故障排查（真实踩坑记录）

| 现象 / 报错 | 原因 | 处理 |
|---|---|---|
| `GraphQL: Merge commits are not allowed on this repository.` | 仓库只允许 squash merge | 使用 `gh pr merge <n> --squash`；需要自定义信息时加 `--subject` / `--body-file` |
| `release-please failed: GitHub Actions is not permitted to create or approve pull requests.` | 仓库未允许 Actions 创建 PR | 开启 Settings → Actions → General 的 "Allow GitHub Actions to create and approve pull requests"（或 `PUT /repos/.../actions/permissions/workflow`，`can_approve_pull_request_reviews=true`），再 `gh run rerun <run_id>` |
| `PR component: undefined does not match configured component: mcp-dbutils` 随后 `There are untagged, merged release PRs outstanding - aborting` | `release-please-config.json` 的 `package-name` 与 `include-component-in-tag: false` 冲突（release-please 17.3.0） | 保持 `packages["."].package-name` 为 `""`；修复配置并 push/re-run 后会自动为已合并的 release PR 创建 release + tag。不要填回 `mcp-dbutils` |
| release PR 的检查一直 `action_required`，或 `gh pr checks` 显示无检查 | bot 创建的 PR 首次运行需要维护者批准 | `gh api -X POST repos/.../actions/runs/<run_id>/approve` 批准 `Quality Assurance` 与 `Code Style` 两个 run |
| `Waiting for a runner to pick up this job` 长时间不动 | GitHub-hosted runner 排队/平台事件（非配置问题） | 查看 <https://www.githubstatus.com>；确认 workflow 用 `ubuntu-latest`（`ubuntu-20.04` 已停用，不要改）；等待恢复；历史案例：2026-12-30 Actions incident 后排队数小时。不要为了绕过而改 workflow 或跳过 CI（publish 也依赖 Actions） |
| `The job was not started because recent account payments have failed / spending limit...` | 账户 Billing/预算问题（本仓库未遇到） | 检查 Settings → Billing and plans 的支付/预算；public repo 标准 runner 免费 |
| 合并 PR 后 issue 未关闭 | squash 自定义 commit body 覆盖了 default；PR body 的 `Closes #N` 才最可靠 | PR body 写 `Closes #N` / `Fixes #N`；合并后检查并手动关闭 |
| 误提交了本地未跟踪文件 | 使用了 `git add .` / `git add -A` | 只 `git add <specific files>`；不要提交 `data/`、`docs/agent-evolution/`、`test_db.sqlite`、`coverage.xml`、本地脚本等 |
| release PR 合并后 release-please 又开了新的 release PR 但内容无关 | 之前未发布的 `fix(ci)` 等 commit 仍是候选（如 #136 含 #132） | 正常现象；不想发就留着（下次变更会累计）或关闭（下次 push 可能重建） |
| SonarCloud / `SONAR_TOKEN` / `FetchError: ... Unexpected end of JSON input` | SonarCloud 集成已移除（PR #135）；历史报错是 token 失效后 API 401 空 body 的 `res.json()` 异常 | 不要重新引入 SonarCloud / `SONAR_TOKEN`；忽略旧文档/旧分支相关描述 |
| `Verify tag matches package version` 失败 | tag 与 `pyproject.toml` 版本不一致 | 让 release-please 生成 tag；不要手工改版本或 tag 名 |

## 6. 全新对话快速检查清单

- [ ] 读本文件；`git status` 确认本地未跟踪文件不被误提交
- [ ] `release-please-config.json` 的 `package-name` 为空字符串 `""`，且 `changelog-sections` 保留（`docs` hidden，避免纯文档提交触发发版）
- [ ] `gh api repos/donghao1393/mcp-dbutils/actions/permissions/workflow` 显示 `can_approve_pull_request_reviews=true`
- [ ] 当前 `.release-please-manifest.json` 版本是多少；是否有打开的 release-please PR
- [ ] 日常改动：issue → 分支 → 本地测试/ruff → 双语 commit → PR（`Closes #N`）→ CI green → `--squash` 合并
- [ ] 发布：合并 release PR（先 approve bot CI）→ 确认 release-please + publish 成功 → 校验 GitHub Release 资产与 PyPI 版本
- [ ] 安全修复：发布 advisory（发布前评论 + credits + CVE 请求）→ 填入 patched version
- [ ] 诚实汇报：未运行的测试（尤其需要 Docker 的集成测试）要明确说明由 CI 运行

## 7. 参考记录

- **1.0.6**：issue #128 → PR #129（安全加固：sqlglot 单语句校验 / 只读 / 写权限表名 AST 提取 / 标识符处理）→ release PR #130（先修复 Actions 允许创建 PR 设置）→ 合并后因 release-please 配置问题（#131 / PR #132）修复后自动创建 v1.0.6 → PyPI；4 条安全公告发布（GHSA-7c7h-33cx-735q、GHSA-p4w6-579p-xjh7、GHSA-392j-7rpc-6435、GHSA-9pq6-qfv9-qccf，patched 1.0.6，已请求 CVE）。
- **1.0.7**：issue #137（来自 #117：YAML 数字密码导致 mysql-connector `argument 3 must be str or None, not int`）→ PR #138（MySQLConfig 字符串字段归一化 + 文档提示）→ release PR #136（同时包含 `fix(ci)` #132 与 `fix(mysql)` #138）→ 自动创建 v1.0.7 → PyPI。
- **SonarCloud 移除**：issue #134 / PR #135（删除 sonarcloud job、配置、文档、脚本，删除 `SONAR_TOKEN` secret）。

---

**最后更新**：2026-12-31（v1.0.7 发布后）
