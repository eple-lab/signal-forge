# PoC 01. draft의 유튜브 전제가 지금도 맞나?

조사일: 2026-12-30. 방법: 공식 문서 읽기. 실제 호출은 맨 아래에 있다.

## 물음
draft는 키워드 없이 `videos.list(chart=mostPopular)`로 지금 뜨는 주제를 찾고, 비싼 `search.list`는 피하는 구조였다. 이 전제가 지금도 맞는가?

## 한 것
하위 에이전트가 공식 문서 두 개를 읽고 draft의 문장과 대조했다.
1. [YouTube Data API 변경 이력](https://developers.google.com/youtube/v3/revision_history)
2. [쿼터 비용 문서](https://developers.google.com/youtube/v3/determine_quota_cost)

## 결과
| 항목 | draft | 공식 문서 | 판정 |
| --- | --- | --- | --- |
| `mostPopular`의 범위 | 전체에서 지금 조회수가 많은 영상 | 2025-07-21부터 Trending Music, Movies, Gaming 차트의 영상. 2025-07-10 공지 | **다름** |
| `search.list` 비용 | 호출당 100유닛, 일 10,000유닛에서 차감 | 별도 한도로 호출당 1, 하루 100회. 2026-06-01 변경 이력에 한도 분리가 있음 | **다름** |
| `videos.list` 비용 | 호출당 1유닛 | 호출당 1유닛 | 같음 |
| 기본 일일 한도 | 10,000유닛 | `search.list`와 `videos.insert`를 뺀 나머지 합계 10,000유닛 | 일부 다름 |

일일 한도는 태평양 시간 자정에 초기화된다. 여러 쪽을 받으면 쪽마다 비용이 든다.

### 설계에 주는 영향
- `mostPopular`만으로는 AI·개발이나 국내 뉴스 이슈를 고르게 찾기 어렵다(문서를 바탕으로 한 추론).
- 하루 검색 횟수는 예전 계산과 같은 100회다(10,000 ÷ 100). 달라진 점은 검색이 다른 호출의 한도를 줄이지 않는다는 것이다.

## 그래서 정한 것
- RSS를 주 소스로, 유튜브를 보조 소스로 쓰는 안을 냈다: [결정 0002](../decisions/0002-source-roles.md)
- 유튜브는 `search.list`로 찾고 `videos.list`로 조회수를 더한다. `mostPopular`는 쓰지 않는다.

## 확인 못 한 것
- `regionCode=KR`과 `videoCategoryId`를 넣었을 때 실제로 오는 영상
- 이 프로젝트에 쓸 키의 실제 한도
- 변경 이력 문서의 뒷부분. 최신순이라 2025년 이후 항목은 읽은 앞부분에 있다고 봤다

## 실제 호출 기록
2026-12-30, `search.list`(조회수 순, `regionCode=KR`, `relevanceLanguage=ko`) 뒤 `videos.list`. 조회수 상위 10개의 제목을 읽었다.

| 시각 | 분야 | 검색어 | 결과 |
| --- | --- | --- | --- |
| 12:10 | 국내, 24시간 | 뉴스 | JTBC, MBC, YTN 등 시사 영상. 최고 2,389,243회. 쓸 만함 |
| 12:10 | AI·개발, 48시간 | AI, 인공지능, LLM, 개발자 | 대부분 해외 오락 영상. 언어 조건을 줘도 걸러지지 않음 |
| 12:11 | AI·개발, 48시간 | 인공지능, AI 뉴스, 챗GPT, 개발자 + 한글 제목만 | 국내 AI 영상 10개. 최고 187,380회. 이슈보다 사용법 영상이 많음 |

그래서 영상은 이슈의 근거가 아니라 관심 신호로만 쓴다([결정 0009](../decisions/0009-youtube-as-interest-signal.md)).
