# LLM Wiki

원본을 매번 다시 검색하는 대신, LLM이 지속적으로 갱신하는 Markdown 지식베이스를 만들기 위한 plugin입니다. 하나의 저장소로 Codex와 Claude Code 양쪽에 설치됩니다.

두 런타임은 `plugins/llm-wiki/`를 공유하되 서로 다른 manifest를 읽으므로, 한쪽 설치가 다른 쪽에 영향을 주지 않습니다.

| | Codex | Claude Code |
|---|---|---|
| marketplace manifest | `.agents/plugins/marketplace.json` | `.claude-plugin/marketplace.json` |
| plugin manifest | `plugins/llm-wiki/.codex-plugin/plugin.json` | `plugins/llm-wiki/.claude-plugin/plugin.json` |
| hook map | `hooks/hooks.json` (`${PLUGIN_ROOT}`) | `hooks/claude-hooks.json` (`${CLAUDE_PLUGIN_ROOT}`) |

## 구성

- `sources/`: 최초 문서, 사용자 메모, 코드 스냅샷 등 변경하지 않는 근거 자료
- `wiki/`: LLM이 요약·통합·상호연결하는 현재 지식
- `system/`: source 처리 상태, SHA-256, 작업 로그, lint 리포트
- `llm-wiki` skill: init, ingest, query, lint 작업 순서와 승인 경계
- Python scripts: 해시, 등록, 인덱스, 검증, 로그처럼 결과가 결정적인 작업

사용자의 모든 발언을 source로 저장하지 않습니다. 보존 가치가 있는 메모만 출처와 함께 등록하고 `unverified`로 취급합니다. 질문은 `wiki/questions/`에 저장합니다.

## Codex 설치

```bash
codex plugin marketplace add jiwonp7747/llm-wiki-framework
codex plugin add llm-wiki@llm-wiki
```

설치 후 새 Codex task를 시작하고 `/hooks`에서 plugin hook을 검토하고 신뢰 처리합니다.

## Claude Code 설치

```bash
claude plugin marketplace add jiwonp7747/llm-wiki-framework
claude plugin install llm-wiki@llm-wiki
```

로컬 클론으로 설치할 때는 절대 경로이거나 `./`로 시작하는 경로를 넘깁니다. `.` 하나만 넘기면 거부됩니다. 설치 후 새 세션을 시작하고 `claude plugin details llm-wiki@llm-wiki`로 확인합니다.

## 사용 예시

Codex는 `$llm-wiki`, Claude Code는 `/llm-wiki`로 호출합니다.

```text
$llm-wiki로 이 프로젝트에 지식베이스를 초기화해줘.
$llm-wiki로 이 PDF를 ingest해줘.
$llm-wiki로 현재 아키텍처를 위키 근거와 함께 설명해줘.
$llm-wiki로 위키의 모순과 오래된 내용을 검사해줘.
```

## Hook

- `SessionStart`: 프로젝트에 `knowledge/SCHEMA.md`가 있으면 관리 규칙을 세션 컨텍스트에 추가합니다. MCP 위키 등록 파일(`~/.config/llm-wiki/wikis.json`)이 있으면 위키가 없는 프로젝트에서도 등록된 위키 이름과 요약 목록을 추가합니다.
- `Stop`: 구조 검증을 실행하고 문제를 알립니다. 파일을 수정하거나 작업을 강제로 계속하지 않습니다.

## 읽기 전용 MCP

`wiki_catalog`, `wiki_info`, `wiki_list`, `wiki_search`, `wiki_find`(의미 검색, 여러 위키), `wiki_read`, `wiki_sources`, `wiki_usage`를 제공합니다. 기본 위키는 작업 디렉터리 기준이며, `~/.config/llm-wiki/wikis.json`에 등록한 다른 위키는 각 도구의 `wiki` 인자에 이름을 넘겨 조회합니다. 기존 원본 등록·인덱스·검증 스크립트는 유지합니다. `uv`와 Python 3.10 이상이 필요하며 첫 실행 때 잠긴 의존성을 설치합니다. Codex와 Claude Code의 연결 설정은 각 런타임의 플러그인 경로 변수를 사용하고 서버 코드는 공유합니다. 업데이트 설치 후 새 세션에서 도구를 확인합니다.

서버는 `knowledge/` 파일을 수정하지 않습니다. 현재 작업 디렉터리부터 가장 가까운 Git 루트까지 위키를 찾으며, 필요하면 `LLM_WIKI_ROOT` 또는 `--root`로 고정합니다. 초기화 전에는 MCP 서버가 시작되지 않으므로 기존 skill로 위키를 초기화한 뒤 재연결합니다.

검색 결과 노출, 목록 노출, 본문 조회를 구분해 위키 밖의 로컬 SQLite에 자동 기록합니다. 작업별 집계에는 동일한 `task_id`를 전달합니다. 통계는 MCP가 반환을 준비한 결과만 측정하며, 셸 조회나 실제 답변 반영 여부는 측정하지 않습니다.

[도구 계약·페이지 이동·저장 위치·제한·연결 안내](../plugins/llm-wiki/skills/llm-wiki/references/mcp.md)를 참고하세요. 기본 검증은 다음과 같습니다.

```bash
uv sync --frozen --project plugins/llm-wiki
uv run --frozen --project plugins/llm-wiki python -m unittest discover -s tests -v
```

## 의미 검색 (선택)

`wiki_find`는 표현이 달라도 뜻이 가까운 페이지를 등록된 모든 위키(또는 `wikis`로 지정한 위키)에서 찾습니다. 결과마다 위키 이름, 페이지, 가장 잘 맞은 절과 줄 범위, 발췌, 점수, 최신 기준일이 붙고, `sections`에는 페이지에서 잘 맞은 절을 최대 `sections`개(기본 3) 더 긴 발췌(`excerpt_chars`, 기본 800자)와 함께 담습니다. 질문이 특정 위키나 프로젝트를 지목하거나 분명히 암시하면 호출 에이전트가 `wiki_catalog`의 이름을 `wikis`에 넘기고(여러 개 가능), 그 외에는 생략해 전체를 검색하며, 지정 검색 결과가 없거나 질문과 관련된 결과가 없으면 `wikis` 없이 다시 검색합니다. 답변에 쓰기 전에 `wiki_read`로 본문을 확인합니다. 정확한 문자열·식별자·정규식 검색은 계속 `wiki_search`를 씁니다.

1. OpenAI 호환 `/embeddings`를 제공하는 임베딩 서버(LM Studio, Ollama 등)를 띄우고 `~/.config/llm-wiki/embedding.json`에 적습니다.

   ```json
   {"url": "http://localhost:1234/v1", "model": "bge-m3-ko", "dim": 1024, "timeout_s": 30}
   ```

   토큰 인증을 켠 엔드포인트(LM Studio 인증 등)는 `LLM_WIKI_EMBED_API_KEY`(또는 파일의 `api_key`)를 설정하면 `Authorization: Bearer`로 보냅니다.

2. 색인을 만들고, 위키가 바뀌면 같은 명령을 다시 실행합니다. 내용이 바뀐 페이지만 다시 임베딩합니다.

   ```bash
   uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/vector_index.py --all-registered   # 또는 --root ./knowledge
   ```

   Git 사본은 먼저 원격을 확인하고, 원격보다 뒤처졌거나 확인에 실패한 위키는 색인하지 않고 보고합니다. 자동으로 pull하지 않습니다. 모델이나 차원을 바꾸면 `--full`로 다시 만듭니다.

- 색인 `vectors.sqlite3`는 위키와 Git 밖(`$XDG_STATE_HOME/llm-wiki/<root 해시>/`)에 있으며 언제든 다시 만들 수 있습니다.
- 임베딩 서버가 꺼져 있으면 키워드 검색으로 대체하고 그 사실을 알립니다. 페이지 본문과 질문은 설정한 임베딩 서버로만 전송됩니다.
- 청킹 규칙·점수·사용량 기록은 [MCP 계약](../plugins/llm-wiki/skills/llm-wiki/references/mcp.md#semantic-search-wiki_find)과 [설계 문서](design-recall-freshness-semantic.ko.md)를 참고합니다.

## MCP 서버 연결

플러그인은 스킬과 훅만 설치하고 MCP 서버를 등록하지 않습니다(0.4.0부터). 세션마다 서버가 따로 뜨지 않도록, 로컬 stdio 서버나 공유 원격 서버 중 하나를 직접 연결합니다. 명령 예시는 [README의 Connect the MCP server](../README.md#connect-the-mcp-server)를 참고합니다.

## 원격 서버 모드 (선택)

세션마다 로컬 stdio MCP 서버를 띄우는 대신, 서버에서 `server.py --transport streamable-http`를 하나만 실행하고 모든 클라이언트가 HTTP로 접근할 수 있습니다. `/healthz`를 뺀 모든 경로는 `LLM_WIKI_HTTP_TOKEN` Bearer 토큰이 필요합니다. 클라이언트의 훅은 `~/.config/llm-wiki/server.json`(`{"url", "token"}`)이 있으면 표준 라이브러리 HTTP 요청만 합니다. 배포·전환·되돌리기는 [원격 서버 모드](remote-server.md)를 참고합니다.

## 사용 기록 대시보드

Blueprint.js 기반 읽기 전용 웹 대시보드에서 도구별 호출 횟수·마지막 호출,
작업별 타임라인, 인덱스, 정본과 원본을 확인할 수 있다.
MCP 도구가 아닌 별도 HTTP 페이지이며, 웹 조회는 MCP 통계에 포함되지 않는다.
실행·빌드·집계 기준은 [대시보드 가이드](dashboard.md)를 따른다.
