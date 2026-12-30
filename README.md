# Signal Forge

> 흩어진 뉴스와 영상 신호에서, 근거를 확인한 이슈만 골라내는 에이전트 팀

**현재 상태: 로컬에서 동작합니다.** 공개 데모 주소와 비교 결과는 아직 없습니다.

## 무엇을 하나요?
분야, 기간, 요청을 넣으면 지금 나온 신호를 이슈별로 나눠 확인하고 **다룬다 / 지켜본다 / 버린다**로 판정한 우선순위 보드를 만듭니다.

예: "최근 48시간 AI·개발 이슈 중 이번 주 블로그 글감을 골라 줘"

## 어떻게 동작하나요?
```mermaid
flowchart TB
    A["요청"] --> B["RSS와 유튜브 신호 수집"]
    B --> C["코디네이터: 이슈 1~5개로 나누기"]
    C --> D["워커: Tavily로 이슈별 근거 확인과 판정, 동시 실행"]
    D --> E["코드: 근거 점검"]
    E -->|"걸린 이슈만 한 번 더"| D
    E --> F["우선순위 보드"]
```

## 설계에서 중요하게 본 것
- **입력에 따라 달라지는 분업:** 코디네이터가 신호를 읽고 이슈의 수와 내용을 정합니다.
- **코드로 확인하는 근거:** 인용한 문장이 원문에 있는지, 출처가 둘 이상인지 검사합니다.
- **코드로 막는 비용:** 도구 호출, 재위임, 토큰, 공개 데모 실행 횟수에 상한을 둡니다.
- **공정한 비교:** 같은 신호, 모델, 도구, 호출 예산으로 단일 에이전트와 비교합니다.
- **외부 글은 자료일 뿐:** 피드에 숨은 지시문을 따르지 않도록 프롬프트와 코드로 막습니다.

## 기술
Python 3.12, LangGraph, FastAPI, HTML, Render

## 진행 상황
- [x] 과제 요구사항 대조
- [x] PRD와 설계 문서 1판
- [x] 신호 수집
- [x] LangGraph 에이전트 팀
- [x] 데모 화면
- [ ] 공개 배포
- [ ] 단일 에이전트 비교
- [ ] 결과 보고서 `REPORT.md`

## 문서
| 궁금한 것 | 문서 |
| --- | --- |
| 전체를 한 번에 | [보고서](REPORT.md) (작성 중) |
| 무엇을 왜 만드나 | [PRD](docs/01-prd.md) |
| 일을 어떻게 나누나 | [아키텍처](docs/02-architecture.md) |
| 성능을 어떻게 재나 | [평가 계획](docs/04-evaluation-plan.md) |
| 비용과 보안은 | [보안과 비용](docs/05-security-and-cost.md) |
| 왜 그렇게 정했나 | [결정 기록](docs/decisions/README.md) |
| 전체 목록 | [문서 목차](docs/README.md) |

## 실행 방법
Python 3.12가 필요합니다. PowerShell 기준입니다.

```powershell
uv venv --python 3.12
uv pip install -r requirements-dev.txt
Copy-Item .env.example .env
.venv\Scripts\python.exe -m uvicorn app.web.server:app --port 8000
```

`.env`에 `OPENAI_API_KEY`를 넣고 `http://127.0.0.1:8000`을 엽니다. `TAVILY_API_KEY`와 `YOUTUBE_API_KEY`는 선택입니다. 키가 없어도 미리 돌린 실제 실행 하나를 볼 수 있습니다.

테스트는 모델과 네트워크를 부르지 않습니다.

```powershell
.venv\Scripts\python.exe -m pytest -q
```
