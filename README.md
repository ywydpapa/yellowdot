# Yellow Dot (엘로닷)

**Yellow Dot**은 동문회, 지역모임, 취미/동호회, 골프모임, 비즈니스 포럼 등 **여러 모임에 소속된 회원이 자신의 모임 목록을 한곳에서 관리하고 전환**할 수 있는 범용 멀티 커뮤니티 및 조직 주소록 플랫폼입니다.

## 주요 특징
- **Yellow Dot 아이콘**: 계란 노른자를 형상화한 원형 브랜드 아이콘 (`static/img/yellowdot-icon.svg`, `static/img/yellowdot-icon.png`, `static/favicon.ico`)
- **다중 모임 관리 허브 (`/dashboard`)**: 한 회원이 여러 모임에 각각 다른 직책(회장, 총무, 회원 등)으로 소속되어 즐겨찾기 및 빠른 전환 가능
- **범용 계층형 조직 구조 (`/orgs`)**: 지역(주소), 학교(동문), 직장/단체 등 상위-하위 조직 구조를 자유롭게 구성
- **모임별 주소록 & 소식/일정 (`/group/{groupNo}`)**: 모임별 회원 연락처, 사업체, 양/음력 생일, 직책 관리 및 공지/일정 게시판 제공
- **유연한 DB 지원**: `.env`에 `dburl` 설정 시 MariaDB/MySQL 연동, 미설정 시 내장 SQLite(`yellowdot.db`)로 즉시 실행

## 실행 방법
```bash
uvicorn main:app --reload --port 8080
```
- 접속 주소: `http://localhost:8080`
- 기본 체험 계정: `admin` / `1234`
