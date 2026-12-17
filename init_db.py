import hashlib
from sqlalchemy import text
from database import IS_SQLITE


def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


async def init_database(db):
    """Yellow Dot 기본 테이블 생성 및 샘플 시드 데이터 초기화"""
    if IS_SQLITE:
        pk_auto = "INTEGER PRIMARY KEY AUTOINCREMENT"
        dt_default = "DATETIME DEFAULT CURRENT_TIMESTAMP"
    else:
        pk_auto = "INT AUTO_INCREMENT PRIMARY KEY"
        dt_default = "DATETIME DEFAULT CURRENT_TIMESTAMP"

    # 1. 조직 / 카테고리 계층 테이블 (주소, 학교, 직장, 기타조직 등)
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydOrganization (
            orgNo {pk_auto},
            orgType VARCHAR(20) NOT NULL DEFAULT 'REGION',
            parentOrgNo INT NULL,
            orgName VARCHAR(100) NOT NULL,
            orgDesc VARCHAR(255) NULL,
            sortOrder INT DEFAULT 1,
            regDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 2. 모임 테이블 (일반모임, 동문회, 지역모임, 골프모임, 취미 등)
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydGroup (
            groupNo {pk_auto},
            orgNo INT NULL,
            groupType VARCHAR(20) NOT NULL DEFAULT 'GENERAL',
            groupName VARCHAR(120) NOT NULL,
            groupDesc VARCHAR(500) NULL,
            isPublic CHAR(1) DEFAULT 'Y',
            regDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 3. 회원 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydMember (
            memberNo {pk_auto},
            loginId VARCHAR(60) NOT NULL UNIQUE,
            password VARCHAR(128) NOT NULL,
            memberName VARCHAR(60) NOT NULL,
            phone VARCHAR(30) NULL,
            email VARCHAR(100) NULL,
            memberMF VARCHAR(5) DEFAULT 'M',
            birthDate VARCHAR(20) NULL,
            birthType CHAR(1) DEFAULT 'S',
            address VARCHAR(200) NULL,
            companyName VARCHAR(100) NULL,
            jobTitle VARCHAR(60) NULL,
            photoPath VARCHAR(255) NULL,
            cardPath VARCHAR(255) NULL,
            role VARCHAR(20) DEFAULT 'USER',
            regDate {dt_default},
            modDate DATETIME NULL,
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 기존 ydMember 테이블에 modDate 컬럼이 없으면 추가
    if IS_SQLITE:
        col_res = await db.execute(text("PRAGMA table_info(ydMember)"))
        existing_cols = {r[1] for r in col_res.fetchall()}
    else:
        col_res = await db.execute(text("""
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ydMember'
        """))
        existing_cols = {r[0] for r in col_res.fetchall()}
    if "modDate" not in existing_cols:
        await db.execute(text("ALTER TABLE ydMember ADD COLUMN modDate DATETIME NULL"))
    if "photoPath" not in existing_cols:
        await db.execute(text("ALTER TABLE ydMember ADD COLUMN photoPath VARCHAR(255) NULL"))
    if "cardPath" not in existing_cols:
        await db.execute(text("ALTER TABLE ydMember ADD COLUMN cardPath VARCHAR(255) NULL"))

    # 4. 다중 모임 소속 매핑 테이블 (Yellow Dot 핵심: 한 회원이 여러 모임을 관리)
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydGroupMember (
            gmId {pk_auto},
            groupNo INT NOT NULL,
            memberNo INT NOT NULL,
            groupRole VARCHAR(20) DEFAULT 'MEMBER',
            roleTitle VARCHAR(50) DEFAULT '회원',
            isFavorite CHAR(1) DEFAULT 'N',
            memo VARCHAR(200) NULL,
            joinDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 5. 모임별 공지 / 일정 / 게시판 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydBoard (
            boardNo {pk_auto},
            groupNo INT NOT NULL,
            boardType VARCHAR(20) DEFAULT 'NOTICE',
            title VARCHAR(200) NOT NULL,
            content TEXT NULL,
            eventDate VARCHAR(30) NULL,
            eventLocation VARCHAR(150) NULL,
            authorNo INT NULL,
            regDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 6. 회원 직장/주소(집) 변경 이력 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydMemberHistory (
            historyNo {pk_auto},
            memberNo INT NOT NULL,
            changeType VARCHAR(20) NOT NULL,
            prevCompanyName VARCHAR(100) NULL,
            newCompanyName VARCHAR(100) NULL,
            prevJobTitle VARCHAR(60) NULL,
            newJobTitle VARCHAR(60) NULL,
            prevAddress VARCHAR(200) NULL,
            newAddress VARCHAR(200) NULL,
            changedBy INT NULL,
            changeDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 7. 공지/일정별 참석자 및 참석메모 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydBoardAttend (
            attendNo {pk_auto},
            boardNo INT NOT NULL,
            memberNo INT NOT NULL,
            attendStatus VARCHAR(20) NOT NULL DEFAULT 'ATTEND',
            attendMemo VARCHAR(300) NULL,
            regDate {dt_default},
            modDate DATETIME NULL,
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 8. 모임별 회비 관리 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydGroupFee (
            feeNo {pk_auto},
            groupNo INT NOT NULL,
            memberNo INT NULL,
            feeType VARCHAR(20) NOT NULL DEFAULT 'INCOME',
            feeTitle VARCHAR(150) NOT NULL,
            amount INT NOT NULL DEFAULT 0,
            feeDate VARCHAR(20) NOT NULL,
            payStatus VARCHAR(20) NOT NULL DEFAULT 'PAID',
            memo VARCHAR(300) NULL,
            createdBy INT NULL,
            regDate {dt_default},
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 9. 모임별 회칙 및 기타 문서 테이블
    await db.execute(text(f"""
        CREATE TABLE IF NOT EXISTS ydGroupDoc (
            docNo {pk_auto},
            groupNo INT NOT NULL,
            docType VARCHAR(20) NOT NULL DEFAULT 'RULE',
            docTypeName VARCHAR(50) NULL,
            title VARCHAR(200) NOT NULL,
            contentType VARCHAR(10) NOT NULL DEFAULT 'TEXT',
            content TEXT NULL,
            filePath VARCHAR(255) NULL,
            fileName VARCHAR(255) NULL,
            authorNo INT NULL,
            regDate {dt_default},
            modDate DATETIME NULL,
            attrib VARCHAR(20) DEFAULT '1000010000'
        )
    """))

    # 기존 ydGroupDoc 테이블에 contentType 컬럼이 없으면 추가
    if IS_SQLITE:
        doc_col_res = await db.execute(text("PRAGMA table_info(ydGroupDoc)"))
        doc_cols = {r[1] for r in doc_col_res.fetchall()}
    else:
        doc_col_res = await db.execute(text("""
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ydGroupDoc'
        """))
        doc_cols = {r[0] for r in doc_col_res.fetchall()}
    if "contentType" not in doc_cols:
        await db.execute(text("ALTER TABLE ydGroupDoc ADD COLUMN contentType VARCHAR(10) NOT NULL DEFAULT 'TEXT'"))
    if "docTypeName" not in doc_cols:
        await db.execute(text("ALTER TABLE ydGroupDoc ADD COLUMN docTypeName VARCHAR(50) NULL"))
    await db.commit()

    # 초기 시드 데이터 확인
    cnt_res = await db.execute(text("SELECT COUNT(*) FROM ydMember"))
    member_count = cnt_res.scalar_one()
    if member_count > 0:
        return

    # 샘플 조직 구조 생성 (주소 / 학교 / 직장·조직)
    orgs = [
        # (orgType, parentOrgNo, orgName, orgDesc, sortOrder)
        ("REGION", None, "부산광역시", "부산 지역 모임 그룹", 1),
        ("REGION", 1, "해운대구", "부산 해운대구 지역", 2),
        ("REGION", None, "서울특별시", "서울 지역 모임 그룹", 3),
        ("SCHOOL", None, "한국고등학교", "한국고 동문회 연대", 4),
        ("SCHOOL", None, "부산대학교", "부산대 동문회 연대", 5),
        ("ORG", None, "IT 전문가 네트워크", "IT·소프트웨어 산업 종사자 조직", 6),
    ]
    for o_type, p_no, o_name, o_desc, s_ord in orgs:
        await db.execute(text("""
            INSERT INTO ydOrganization (orgType, parentOrgNo, orgName, orgDesc, sortOrder)
            VALUES (:orgType, :parentOrgNo, :orgName, :orgDesc, :sortOrder)
        """), {
            "orgType": o_type,
            "parentOrgNo": p_no,
            "orgName": o_name,
            "orgDesc": o_desc,
            "sortOrder": s_ord
        })

    # 샘플 모임 생성
    groups = [
        (4, "ALUMNI", "한국고 25회 동창회", "한국고등학교 제25회 졸업생 정기 동창 모임입니다."),
        (2, "GOLF", "해운대 주말 골프회", "매월 둘째 주 토요일 정기 라운딩을 진행하는 친목 골프 모임입니다."),
        (6, "BUSINESS", "IT 리더스 포럼", "개발·기획·대표 등 IT 업계 선후배 네트워킹 모임입니다."),
        (1, "HOBBY", "부산 갈맷길 산악회", "부산의 아름다운 산과 해안길을 함께 걷는 건강 모임입니다."),
    ]
    for org_no, g_type, g_name, g_desc in groups:
        await db.execute(text("""
            INSERT INTO ydGroup (orgNo, groupType, groupName, groupDesc)
            VALUES (:orgNo, :groupType, :groupName, :groupDesc)
        """), {
            "orgNo": org_no,
            "groupType": g_type,
            "groupName": g_name,
            "groupDesc": g_desc
        })

    # 샘플 회원 생성
    pw_hash = hash_pw("1234")
    members = [
        ("admin", pw_hash, "김노란", "010-1234-5678", "yellow@yellowdot.kr", "M", "1980-05-15", "S", "부산시 해운대구", "(주)엘로닷", "대표이사", "ADMIN"),
        ("kim", pw_hash, "박하늘", "010-2345-6789", "sky@yellowdot.kr", "F", "1982-08-20", "L", "부산시 수영구", "하늘디자인", "실장", "USER"),
        ("lee", pw_hash, "이푸름", "010-3456-7890", "blue@yellowdot.kr", "M", "1979-11-03", "S", "서울시 강남구", "넥스트테크", "이사", "USER"),
        ("park", pw_hash, "정다정", "010-4567-8901", "dajung@yellowdot.kr", "F", "1985-03-22", "S", "부산시 해운대구", "해운대치과", "원장", "USER"),
        ("choi", pw_hash, "최성실", "010-5678-9012", "choi@yellowdot.kr", "M", "1980-09-10", "L", "부산시 동래구", "성실세무법인", "세무사", "USER"),
    ]
    for m in members:
        await db.execute(text("""
            INSERT INTO ydMember (
                loginId, password, memberName, phone, email, memberMF,
                birthDate, birthType, address, companyName, jobTitle, role
            ) VALUES (
                :loginId, :password, :memberName, :phone, :email, :memberMF,
                :birthDate, :birthType, :address, :companyName, :jobTitle, :role
            )
        """), {
            "loginId": m[0], "password": m[1], "memberName": m[2], "phone": m[3],
            "email": m[4], "memberMF": m[5], "birthDate": m[6], "birthType": m[7],
            "address": m[8], "companyName": m[9], "jobTitle": m[10], "role": m[11]
        })

    # 다중 모임 소속 매핑 (한 회원이 여러 모임에 각각 다른 직책으로 소속)
    memberships = [
        # 김노란(1): 4개 모임 모두 소속 (각기 다른 직책 & 즐겨찾기)
        (1, 1, "ADMIN", "회장", "Y"),
        (2, 1, "STAFF", "총무", "Y"),
        (3, 1, "MEMBER", "정회원", "N"),
        (4, 1, "MEMBER", "산행대장", "Y"),
        # 박하늘(2): 1, 2, 4번 모임 소속
        (1, 2, "STAFF", "총무", "Y"),
        (2, 2, "MEMBER", "정회원", "Y"),
        (4, 2, "MEMBER", "정회원", "N"),
        # 이푸름(3): 1, 3번 모임 소속
        (1, 3, "MEMBER", "정회원", "N"),
        (3, 3, "ADMIN", "포럼의장", "Y"),
        # 정다정(4): 2, 4번 모임 소속
        (2, 4, "MEMBER", "정회원", "Y"),
        (4, 4, "STAFF", "재무", "Y"),
        # 최성실(5): 1, 2, 3번 모임 소속
        (1, 5, "MEMBER", "감사", "N"),
        (2, 5, "MEMBER", "정회원", "N"),
        (3, 5, "MEMBER", "정회원", "N"),
    ]
    for g_no, m_no, g_role, r_title, is_fav in memberships:
        await db.execute(text("""
            INSERT INTO ydGroupMember (groupNo, memberNo, groupRole, roleTitle, isFavorite)
            VALUES (:groupNo, :memberNo, :groupRole, :roleTitle, :isFavorite)
        """), {
            "groupNo": g_no,
            "memberNo": m_no,
            "groupRole": g_role,
            "roleTitle": r_title,
            "isFavorite": is_fav
        })

    # 샘플 공지 / 일정
    boards = [
        (1, "NOTICE", "2026년 한국고 25회 정기총회 안내", "동문 여러분의 많은 참석 부탁드립니다.", "2026-12-20 18:30", "부산 서면 롯데호텔", 1),
        (2, "EVENT", "12월 해운대 주말 골프회 정기 라운딩", "오전 7시 30분 첫 조 티오프입니다.", "2026-12-19 07:30", "양산CC (누리/가온)", 1),
        (3, "NOTICE", "연말 IT 리더스 포럼 세미나 공지", "AI 시대의 커뮤니티 플랫폼 구축 사례 공유", "2026-12-22 19:00", "센텀시티 벤처타운", 3),
        (4, "EVENT", "이기대~광안리 해안 트레킹 공지", "편한 운동화와 물 지참 부탁드립니다.", "2026-12-26 09:00", "이기대 입구 주차장", 4),
    ]
    for g_no, b_type, title, content, e_date, e_loc, a_no in boards:
        await db.execute(text("""
            INSERT INTO ydBoard (groupNo, boardType, title, content, eventDate, eventLocation, authorNo)
            VALUES (:groupNo, :boardType, :title, :content, :eventDate, :eventLocation, :authorNo)
        """), {
            "groupNo": g_no, "boardType": b_type, "title": title,
            "content": content, "eventDate": e_date, "eventLocation": e_loc, "authorNo": a_no
        })

    await db.commit()
