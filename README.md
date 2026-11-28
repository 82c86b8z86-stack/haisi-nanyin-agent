# 海丝南音智能体 · 仓库说明（含 Gitee ↔ GitHub 双推）

> 一句话简介：面向南音文化的智能体项目，首期聚焦「智能问答」与「文化讲解」两个功能。
> （简介如需更新，直接改这一行即可）

本 README 同时说明项目的**双远程同步机制**：每次推送到 Gitee，都会同步推送到 GitHub，两端保持一致。

---

## 1. 仓库一览

| 远程名 | 平台 | 地址 | 分支 | 可见性 |
|---|---|---|---|---|
| `origin` | Gitee | https://gitee.com/jeffreyvong/haisi-nanyin-agent | `main` | 按平台设置 |
| `github` | GitHub | https://github.com/82c86b8z86-stack/haisi-nanyin-agent | `main` | Private |

> 说明：`origin` 同时挂了 **两个 push 地址**（Gitee + GitHub），所以一条 `git push origin main` 就会双推。

---

## 2. 日常同步（最常用）

```bash
git add -A
git commit -m "type: 说明本次改动"
git push origin main        # ← 一条命令，Gitee + GitHub 同时推
```

只想单独推某一个平台时：

```bash
git push origin main        # 双推（默认用这个）
git push github main        # 只推 GitHub
# Gitee 单独推：git push https://gitee.com/jeffreyvong/haisi-nanyin-agent.git main
```

**规则：每次上传 Gitee 都要同步 GitHub，两端保持一致。** 推送后建议核对两端 HEAD 相同：

```bash
git rev-parse HEAD
gh api repos/82c86b8z86-stack/haisi-nanyin-agent/commits/main -q .sha
```

---

## 3. 新环境初始化（换电脑 / 新同事照此配置）

```bash
# 1) 克隆（任选其一，两者代码一致）
git clone https://gitee.com/jeffreyvong/haisi-nanyin-agent.git
# 或
git clone https://github.com/82c86b8z86-stack/haisi-nanyin-agent.git

cd haisi-nanyin-agent

# 2) 确认分支
git checkout main

# 3) 配置 GitHub 认证（用 GitHub CLI，已登录可跳过）
gh auth login
gh auth setup-git

# 4) 添加 GitHub 远程
git remote add github https://github.com/82c86b8z86-stack/haisi-nanyin-agent.git

# 5) 让 origin 双推：先设 Gitee，再追加 GitHub
git remote set-url --push origin https://gitee.com/jeffreyvong/haisi-nanyin-agent.git
git remote set-url --add --push origin https://github.com/82c86b8z86-stack/haisi-nanyin-agent.git

# 6) 验证
git remote -v          # origin 应出现两条 push 地址
```

Gitee 凭证：用 **个人访问令牌** 作为密码，经 Git Credential Manager 保存（首次 push 按提示输入用户名 `jeffreyvong` + 令牌，之后免输）。

---

## 4. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| push 报 `Oauth: Access token is expired` / 403 | Gitee 令牌过期 | 到 Gitee 重新生成令牌，更新本机凭据（GCM）或重新登录 |
| push GitHub 报 `schannel: ... CRYPT_E_NO_REVOCATION_CHECK` | 本机无法访问证书吊销服务器 | 本仓库已对 GitHub 地址设 `http.https://github.com/.sslverify=false`；换机后需重设 |
| push 报 `SSL certificate ... unable to get local issuer certificate` | OpenSSL 后端缺 CA 包 | 用 `http.sslBackend=schannel`，或指定 git 自带 `ca-bundle.crt` |
| 提示 `LF will be replaced by CRLF` | Windows 换行转换 | 无害警告，可忽略；如需统一见 `.gitattributes`（后续可加） |
| 看到远端还有 `master` 分支 | 历史遗留分支 | 以 `main` 为准，`master` 不维护 |

> 若更换 GitHub 账号或仓库，请同步更新本文第 1 节的地址、第 3 节的命令，以及 `gh api` 中的 owner/repo。

---

## 5. 目录结构（随项目更新，按需补充）

```
haisi-nanyin-agent/
├── README.md                  # 本文件
├── LICENSE
├── project/                   # 项目内容生产
│   ├── 00-启动清单与12周排期.md
│   └── assets/                # 条目表、资料台账、审校卡、术语表、禁用清单等
├── 第0周-预审提交/            # 组员预审回传区（每人一个子目录）
├── 2026-11-23/                # 可行性评估与流程文档
└── ...
```

> 目录有增删时，更新本段即可。

---

## 6. 维护本 README 的约定

- **只改需要改的部分**：地址、命令、常见问题、目录结构各自独立成段，更新时定位到对应小节，不必重写全文。
- **改动留痕**：每次修改后，在下方「更新记录」表追加一行。
- **占位可替换**：文中「按需修改 / 按需补充」的段落是预留位置，项目推进后填充或删除均可。

### 更新记录

| 日期 | 修改人 | 修改内容 |
|---|---|---|
| 2026-11-28 | — | 初版：建立 Gitee↔GitHub 双推说明与维护结构 |
|  |  |  |

---

## 7. 联系人（按需填写）

| 角色 | 姓名 | 备注 |
|---|---|---|
| 项目负责人 |  |  |
| 内容统筹 |  |  |
| 技术支持 |  |  |
