# 데이터와 API 계약

병렬로 개발할 때 모두가 맞추는 약속이다. 바꿀 때는 이 문서를 먼저 고친다.

## 데이터 형식
| 형식 | 필드 |
| --- | --- |
| `Request` | `query`, `field`, `hours`, `audience` |
| `Signal` | `id`, `source`, `kind`(article/video/trend), `title`, `text`, `url`, `domain`, `published_at`, `metrics` |
| `Task` | `id`, `title`, `instruction`, `signal_ids` |
| `Evidence` | `signal_id`, `quote` |
| `WorkerResult` | `task_id`, `attempt`, `status`(ok/failed), `verdict`, `reason`, `evidence`, `not_found`, `found`, `trace` |
| `Trace` | `instruction`, `tool_calls`, `input_tokens`, `output_tokens`, `started_at`, `ended_at`, `error` |
| `Review` | `task_id`, `attempt`, `passed`, `failed_checks` |
| `Board` | `cards`, `order_reason`, `warnings` |
| `Run` | `id`, `mode`(team/single), `status`, `request`, `snapshot_id`, `tasks`, `results`, `reviews`, `board`, `usage`, `error` |

- 판정 값: `cover`(다룬다), `watch`(지켜본다), `drop`(버린다)
- 시각: UTC ISO 8601. 화면에서만 한국 시간으로 바꾼다.
- `metrics`: 조회수처럼 소스가 준 값만 넣는다. 없으면 빈 객체이며 0으로 채우지 않는다.
- 주소는 LLM이 쓰지 않는다. `signal_id`로 코드가 찾아 붙인다.

## 워커 도구
| 도구 | 하는 일 |
| --- | --- |
| `read_signals(signal_ids)` | 스냅샷에 있는 신호를 한 번에 6개까지 읽는다 |
| `search_signals(query)` | 같은 스냅샷에서 관련 신호를 찾는다 |
| `web_search(query)` | Tavily로 최근 뉴스를 5건까지 찾아 새 신호(`w…`)로 더한다. 키가 있을 때만 |

팀과 단일 에이전트가 같은 도구를 쓴다. 임의의 주소를 직접 여는 도구는 주지 않는다.

## 파일
| 위치 | 내용 | 저장소 |
| --- | --- | --- |
| `data/inputs.json` | 비교 입력과 사람이 나눠 본 분업 | 올림 |
| `data/snapshots/*.json` | 고정한 신호. 본문 칸은 우리가 새로 쓴 요약 | 올림 |
| `data/local-snapshots/*.json` | 같은 신호의 매체 원문. 비교는 이것으로 잰다 | 올리지 않음 |
| `output/runs/*.json` | 실행 결과와 로그 | 데모와 비교에 쓴 것만 올림 |
| `output/compare.json` | 지표 | 올림 |

## API
키는 `POST /api/runs`의 `X-OpenAI-Key`, `X-YouTube-Key`(선택), `X-Tavily-Key`(선택) 헤더로만 받는다. 서버에 `.env` 키가 있으면 생략할 수 있다.

| 요청 | 하는 일 | 응답 |
| --- | --- | --- |
| `GET /healthz` | 서버 상태 | `{"status":"ok"}` |
| `GET /api/examples` | 저장된 실행 목록 | `Run` 요약 배열 |
| `GET /api/examples/{id}` | 저장된 실행 | `Run` |
| `GET /api/status` | 서버 키 유무, 남은 횟수, 실행 중 여부 | `{"server_key","remaining_today","busy"}` |
| `POST /api/runs` | 실행 시작 | 202, `{"id":"..."}` |
| `GET /api/runs/{id}` | 진행 상태와 결과 | `Run` |

실행은 뒤에서 돌고 화면은 2초마다 상태를 묻는다. 오류는 400(잘못된 입력, 10KB 초과, 키 없음), 404(없는 실행), 429(한도 초과)으로 구분하고 본문은 `{"error": "안내문"}`이다. 내부 경로나 키는 드러내지 않는다.
