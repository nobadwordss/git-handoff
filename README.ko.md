# git-handoff

**코딩 에이전트에게 지난 세션 이후 Git 워크트리에서 무엇이 바뀌었는지, 그리고 다른 워크트리도 함께 고치고 있는 파일이 무엇인지 보여줍니다.**

[English](./README.md) | [한국어](./README.ko.md)

![두 워크트리가 auth.py를 고치는 장면: fix/auth는 변경을 커밋하고 feat/session은 같은 파일을 수정하는 중이며, git handoff가 양쪽에 겹침을 알려줍니다.](docs/demo.gif)

여러 에이전트를 워크트리에 나눠 동시에 돌리면, 새 세션은 아무것도 모른 채 시작합니다. 다른 워크트리에 커밋 안 된 수정이 생겼는지, 브랜치가 움직였는지, 푸시 안 한 커밋이 있는지 알 수 없죠. `git handoff`는 에이전트 세션이 시작될 때마다 레포와 모든 워크트리의 상태를 스냅샷으로 남기고, 지난 세션 이후 무엇이 바뀌었는지 알려줍니다.

두 워크트리가 같은 파일을 고치고 있으면 경고도 해줍니다. 아래 예시에서는 한 에이전트가 `fix/auth`에서 `auth.py`의 타임아웃을 바꿔 커밋했고, 다른 에이전트는 `feat/session`에서 같은 파일을 고치는 중입니다. 머지할 때 터질 충돌을 지금 미리 알 수 있습니다.

```console
$ git handoff
# projects — 2026-11-30T13:37:12+09:00 (3 items)

## Changes since 2026-11-30T09:00:00+09:00
- /tmp/demo/api-auth
  - 'auth.py' is now changed in commits on this branch
  - head: ba43a96 → 91db20d
  - last_commit.subject: Set the session timeout → Shorten the session timeout
- /tmp/demo/api-session
  - changes.modified: 0 → 1
  - 'auth.py' now has uncommitted changes (.M)

## Needs attention
- /tmp/demo/api: No Git remotes configured
- /tmp/demo/api-auth: Overlaps with other worktrees: 'auth.py' also changed on feat/session (uncommitted) · No Git remotes configured
- /tmp/demo/api-session: Overlaps with other worktrees: 'auth.py' also changed on fix/auth (committed) · 1 tracked file with uncommitted changes · No Git remotes configured

## Summary
- /tmp/demo/api: main @ ba43a96 · last commit 2026-11-30 · clean
- /tmp/demo/api-auth: fix/auth @ 91db20d · last commit 2026-11-30 · clean
- /tmp/demo/api-session: feat/session @ ba43a96 · last commit 2026-11-30 · 1 changed file · .M 'auth.py'
```

- **겹침 경고.** 여러 워크트리에서 함께 바뀐 파일을 알려줍니다. 브랜치에 커밋된 변경이든, 아직 커밋 안 된 수정이든 모두 봅니다.
- **명령 두 줄로 설정.** `pipx install` 한 다음 `git handoff setup claude` 또는 `setup codex`.
- **읽기 전용.** 레포를 절대 수정하지 않고, 아무것도 고치지 않으며, sudo도 요구하지 않습니다. `setup`만 파일을 쓰며, 그것도 지정한 에이전트 설정 파일 하나뿐입니다.
- **의존성 없음.** Python 3.10 이상 표준 라이브러리와 Git만 있으면 됩니다.
- **사람에겐 텍스트, 에이전트에겐 JSON.** `--report-json`은 변경 사항, 주의할 점, 워크트리별 상태를 객체 하나로 줍니다.

## 빠른 시작

```sh
pipx install git+https://github.com/nobadwordss/git-handoff
git handoff setup claude      # 또는: git handoff setup codex
```

이게 전부입니다. 이제 어느 레포에서든 에이전트 세션이 시작될 때마다 지난 세션 이후 바뀐 내용을 보고받습니다.

직접 확인하고 싶으면 레포 안에서 `git handoff`를 실행하세요. `git status`처럼 보기만 하고, 에이전트가 비교하는 기준점은 건드리지 않습니다.

## 코딩 에이전트 연결

| 명령 | 하는 일 |
| --- | --- |
| `git handoff setup claude` | `~/.claude/settings.json`에 `SessionStart` 훅을 추가합니다. Claude Code는 새 세션이나 이어서 하는 세션마다 `git handoff start`를 실행하고, 그 보고서를 세션 컨텍스트에 넣습니다. |
| `git handoff setup codex` | `~/.codex/AGENTS.md`에 짧은 섹션을 추가해서, Codex가 세션 시작 때 `git handoff start`를 실행하게 합니다. |

두 명령 모두 파일의 다른 내용은 그대로 두고, 이미 설정돼 있으면 아무것도 하지 않으며, `--remove`로 되돌릴 수 있습니다. 현재 레포에만 설정하려면 `--repo`를 붙이세요. 레포 안에 `.claude/settings.json`이나 `AGENTS.md`를 만들어 주니, 커밋하면 모든 워크트리에 적용됩니다.

`git handoff start`는 에이전트가 실행하는 명령입니다. 현재 레포와 워크트리에서 지난 세션 이후 바뀐 내용을 보고한 뒤 새 기준점을 저장합니다. Git 레포 밖에서는 아무것도 출력하지 않으니 전역 설정이어도 안전합니다.

<details>
<summary>직접 설정하기</summary>

Claude Code는 `~/.claude/settings.json`이나 프로젝트의 `.claude/settings.json`에:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [{ "type": "command", "command": "git handoff start" }]
      }
    ]
  }
}
```

Codex처럼 `AGENTS.md`를 읽는 에이전트에는:

```markdown
## Session start (git-handoff)

At the start of each session, run `git handoff start` and read its output before making changes.
```

</details>

## 요구 사항

Python 3.10 이상과 `git worktree list --porcelain -z`를 지원하는 Git이 필요합니다.

| | Linux | macOS |
| --- | --- | --- |
| 워크트리 변경 사항과 겹침 경고 (`projects`) | 지원 | 지원 |
| 시스템 점검 (`machine`) | Fedora + GNOME | 미지원 |

워크트리 기능은 CI에서 Ubuntu와 macOS로 테스트하며, Apple Silicon Mac(macOS 26.5, Git 2.56)에서도 직접 확인했습니다.

**macOS:** 기본으로 깔린 `python3`가 3.9일 수 있는데, 이 버전은 너무 오래돼서 쓸 수 없습니다. Homebrew로 pipx를 설치하면 최신 Python이 함께 깔리니, 그다음 빠른 시작을 따라 하세요.

```sh
brew install pipx
pipx ensurepath
```

명령어 이름이 `git-handoff`라서 Git이 하위 명령으로 인식합니다. `git handoff`로 실행하세요. 도움말은 `git handoff -h`입니다. `git handoff --help`는 Git이 매뉴얼 페이지를 찾으려고 해서 동작하지 않습니다.

설치 없이 클론해서 쓰려면 클론한 폴더를 `PATH`에 넣으세요. 실행 스크립트는 `/usr/bin/python3`를 쓰며, 다른 Python 3.10 이상을 쓰려면 `GIT_HANDOFF_PYTHON`을 지정하세요.

```sh
git clone https://github.com/nobadwordss/git-handoff.git
export PATH="$PWD/git-handoff:$PATH"
```

## 사용법

```sh
git handoff                          # 저장된 기준점과 비교만 함. 아무것도 바꾸지 않음
git handoff --save                   # 비교한 뒤 지금 상태를 새 기준점으로 저장
git handoff start                    # 에이전트용: 비교한 뒤 저장 (현재 레포만)
git handoff --report-json            # 변경 사항, 주의할 점, 워크트리 상태를 JSON으로
git handoff --json                   # 전체 스냅샷을 JSON으로
git handoff --project ~/src/api      # 특정 레포와 그 워크트리들
git handoff projects --root ~/Projects --root ~/src   # 이 폴더들 아래의 모든 프로젝트
```

Git 레포 안에서 `git handoff`를 실행하면 그 레포와 연결된 워크트리를 검사합니다. 레포 밖에서 실행하면 프로젝트 폴더 아래의 모든 프로젝트를 검사하고, Linux에서는 [머신 레이어](#부가-기능-머신-레이어-fedora--gnome)도 검사합니다.

텍스트 보고서는 세 부분으로 나뉩니다. **Changes**는 저장된 기준점과 달라진 점, **Needs attention**은 지금 주의할 점(이전부터 계속된 것 포함), **Summary**는 항목별 한 줄 요약입니다. `--save`를 붙이거나 `git handoff start`를 실행할 때만 저장됩니다.

### 임시 레포로 체험해 보기

워크트리 두 개가 있는 임시 레포와 별도 스냅샷 저장소를 만들고, 두 워크트리에서 같은 파일을 고칩니다.

```sh
demo=$(mktemp -d)
git init -q -b main "$demo/api"
printf 'SESSION_TIMEOUT = 900\n' > "$demo/api/auth.py"
git -C "$demo/api" add auth.py
git -C "$demo/api" -c user.name=Demo -c user.email=demo@example.invalid \
    -c commit.gpgSign=false commit -qm "Set the session timeout"
git -C "$demo/api" worktree add -qb fix/auth "$demo/api-auth"
git -C "$demo/api" worktree add -qb feat/session "$demo/api-session"
git handoff --project "$demo/api" --store "$demo/snapshots" --save > /dev/null

printf 'SESSION_TIMEOUT = 600\n' > "$demo/api-auth/auth.py"
git -C "$demo/api-auth" -c user.name=Demo -c user.email=demo@example.invalid \
    -c commit.gpgSign=false commit -qam "Shorten the session timeout"
printf 'SESSION_TIMEOUT = 1800\n' > "$demo/api-session/auth.py"
git handoff --project "$demo/api" --store "$demo/snapshots"
```

두 워크트리 모두 `auth.py`가 겹친다고 나오면 됩니다.

## 무엇을 검사하나요

레포마다 HEAD, 브랜치, 마지막 커밋, 원격 이름, 파일 상태, 업스트림과의 차이, 다른 브랜치의 푸시 안 한 커밋, stash, 빌드 결과물 크기를 기록합니다. 앞서거나 뒤처진 커밋 수는 마지막 fetch 기준입니다. Git 레포가 아닌 폴더도 알려주고, 빌드 결과물이 합쳐서 1GiB를 넘으면 표시합니다.

레포와 연결된 워크트리들은 기준점 하나를 공유합니다. 프로젝트 폴더 밖에 있는 워크트리도 포함됩니다.

### 워크트리 간 겹침

워크트리마다 메인 체크아웃의 HEAD에서 갈라져 나온 뒤 커밋으로 바뀐 파일도 기록합니다. 같은 레포의 두 워크트리가 같은 파일을 바꾸고 있으면 겹침으로 알려줍니다. 커밋 안 된 수정이든, 메인 체크아웃에 아직 들어가지 않은 커밋이든 마찬가지입니다. 다른 워크트리의 브랜치에서 갈라져 나온 브랜치처럼 같은 커밋 버전을 공유하는 경우는, 양쪽 모두 커밋 안 된 수정이 있을 때만 겹침으로 봅니다. 브랜치가 메인 체크아웃에 머지되면 그 파일은 더 이상 세지 않습니다. 추적 안 되는 파일은 비교하지 않습니다.

JSON 보고서의 필드 설명은 [영어 README](./README.md#reading-the-json-report)를 참고하세요.

## 부가 기능: 머신 레이어 (Fedora + GNOME)

`git handoff machine`은 같은 스냅샷 비교 방식을 로컬 시스템에 적용합니다. Fedora와 GNOME 환경을 대상으로 합니다. 다른 시스템에서는 이름을 직접 지정할 때만 실행되며, 대부분의 점검이 오류로 나옵니다.

- **시스템:** OS와 커널, 세션 종류, SELinux, Secure Boot, NVIDIA 드라이버, 파일 시스템 사용량, 실패한 systemd 유닛, 켜져 있는 GNOME 확장
- **패키지:** 활성화된 DNF 저장소, 저장소에 없는 설치된 RPM, 캐시된 업데이트 수, Flatpak 앱, `snap` 명령 사용 가능 여부
- **홈 폴더:** 용량이 큰 숨김 폴더, `~/.local/bin`의 링크
- **네트워크:** 외부에서 접속 가능한 포트를 프로토콜·포트·주소 종류별로 묶어서 보여주고, 방화벽 기본 영역이 모든 트래픽을 허용하거나 포트를 1,000개 이상 열어두면 표시

Codex, Claude Code, Paseo 버전과 등록된 MCP 서버, 사용량을 보여주는 `agents` 레이어도 계획 중입니다.

## 설정과 저장 위치

설정 파일(선택)은 `${XDG_CONFIG_HOME:-~/.config}/git-handoff/config.json`에 둡니다. 다른 파일을 쓰려면 `--config FILE`을 쓰세요.

```json
{
  "projects": {"roots": ["~/Projects", "~/src"]},
  "machine": {
    "extension_allowlist": ["background-logo@fedorahosted.org"],
    "allow_flatpak": false,
    "allow_snap": false
  }
}
```

프로젝트 폴더 기본값은 `~/Projects`이고, `~/프로젝트`가 있으면 그쪽을 씁니다. 설정 파일이나 명령줄에서 지정한 폴더가 우선합니다.

스냅샷은 `${XDG_STATE_HOME:-~/.local/state}/git-handoff/`에 저장됩니다. `--store DIR`로 바꿀 수 있습니다.

이 프로젝트의 예전 이름은 Checkup입니다. 위 위치에 `checkup/` 데이터가 있고 `git-handoff/`가 아직 없으면 예전 위치를 계속 씁니다.

스냅샷과 보고서에는 호스트 이름, 절대 경로, 추적 안 되는 파일 이름, 네트워크 프로필 이름이 들어갈 수 있습니다. 스냅샷 저장소는 공개할 레포 밖에 두세요.

## 테스트

```sh
python3 -m unittest discover -s tests
```

## 라이선스

[MIT](./LICENSE)
