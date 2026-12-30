# 0003. Render에 배포한다

상태: 배포는 eple 결정, 장소는 Claude 제안으로 확인 대기 (2026-12-30)

## 배경
eple: "배포되야돼(깃헙 페이지스 or render 무료클라우드)". 채점 기준은 데모 화면에 넣은 입력으로 LangGraph 팀이 실행되는 것이다.

## 선택지
| 선택지 | 장점 | 단점 |
| --- | --- | --- |
| GitHub Pages만 | 단순하고 늘 켜져 있다 | [정적 호스팅](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)이라 Python 팀을 실행하고 키를 숨길 서버가 없다 |
| **Render 하나** | 화면과 Python 서버를 한 주소에 둔다 | 잠들면 깨는 데 약 1분 걸린다 |
| Pages 화면 + Render 서버 | 화면이 빨리 뜬다 | 배포가 둘이고 서버 간 접근 설정이 늘어난다 |

## 제안과 근거
3시간 안에 실제 실행까지 보여 주려면 Render 하나가 가장 단순하다. 저장된 실행을 함께 넣어 모델 한도를 넘어도 결과를 볼 수 있게 한다.

## 결과
무료 서버의 제약과 대응은 [배포 문서](../06-deployment.md)에 둔다.
