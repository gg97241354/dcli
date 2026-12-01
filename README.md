# 디시인사이드 CLI와 대화형 터미널 UI

공개 갤러리의 글 목록·본문·댓글을 터미널에서 읽고, 지정 페이지 범위에서
제목·제목+내용·닉네임·공개 식별 코드·댓글 내용을 검색합니다. Python 3.11 이상이 필요합니다.

## 설치

PowerShell에서 이 폴더로 이동한 다음 실행합니다. 활성화 명령 없이도 사용할 수 있습니다.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\dcinside.exe --help
```

가상환경을 활성화했거나 설치 경로가 PATH에 있다면 아래 예시처럼 `dcinside`로 실행합니다.
같은 가상환경의 `python -m dcinside_cli`도 사용할 수 있습니다.
Linux/macOS에서는 `.venv/bin/python -m pip install .` 후 `.venv/bin/dcinside`로 실행합니다.

소스 저장소에는 사전 빌드한 Windows 실행 파일을 포함하지 않습니다. 위의 Python 설치 방법을 사용하세요.

## 대화형 UI 실행

```shell
dcinside
dcinside ui aoegame
dcinside ui aoegame --start 1 --end 3 --sort newest
dcinside-ui aoegame
```

0.2.0부터 인자 없이 실행한 `dcinside`는 기본 갤러리 `programming`의 UI를 엽니다.
기존 `list`, `search`, `post`, `comments` 명령도 그대로 사용할 수 있습니다.
자동화에서는 명령과 `--json`을 명시하세요. UI는 입출력이 연결된 대화형 터미널에서 실행합니다.
Windows Terminal을 권장하며, 120열 × 35행 정도가 편합니다. 80열 × 30행에서는 목록과 본문을 위아래로 배치합니다.

Codex CLI의 하단 입력창과 슬래시 명령, 키보드 중심 흐름을 참고한 터미널 리더입니다.
참고 프로젝트: [OpenAI Codex CLI](https://github.com/openai/codex).

- 위쪽에서 갤러리·시작·끝·정렬을 지정하고 **조회**를 클릭합니다.
- 글을 한 번 클릭하면 본문이 열립니다. 목록에서 방향키로 이동한 뒤 Enter를 눌러도 됩니다.
- 본문 옆 **댓글** 버튼으로 댓글을 읽고 **본문** 버튼으로 돌아갑니다. 각 읽기 영역은 스크롤할 수 있습니다.
- 하단에 검색어를 입력하고 Enter 또는 **검색**을 누릅니다. 방식은 **제목·제목+내용·닉네임·식별 코드·댓글 내용**입니다.
- **전체 목록**은 검색을 해제합니다. **이전·다음**은 현재 범위의 페이지 수만큼 이동합니다.
- `Ctrl+A`로 입력란 전체 선택, `Ctrl+L`로 검색창 이동, `F5`로 새로고침, `F1`로 도움말, `Ctrl+Q`로 종료합니다.
- 조회 중에도 입력할 수 있습니다. 새 조회를 시작하면 이전 응답이 새 화면을 덮어쓰지 않습니다.
- 0.4.5부터 상단 보조 문구·선택 행 안내·상시 명령 예시·본문 완료 상태 줄을 제거하고,
  페이지 이동 버튼을 한 줄 높이로 표시합니다. 말머리는 약칭만 읽고 6칸 너비로 표시합니다.
  슬래시 명령은 입력창과 도움말에서 계속 사용할 수 있습니다.
- 글을 열면 텍스트가 먼저 나타납니다. 이미지 자리는 `로드중...`으로 표시되며, 다운로드·변환 후 원래 위치에 ASCII 그림이 자동으로 나타납니다.
- 이미지 로드 중에도 검색·댓글·다른 글로 이동할 수 있습니다. 이미지 완료 시 스크롤을 맨 위로 이동시키지 않습니다.

입력창은 다음 명령도 지원합니다. 일반 문장은 선택한 검색 방식의 검색어로 처리합니다.

| 입력 | 동작 |
| --- | --- |
| `/gallery aoegame` | 갤러리 변경, 검색·페이지 초기화 |
| `/page 3` | 3페이지만 조회 |
| `/range 2 5` | 2~5페이지 조회 |
| `/sort newest` | 최신순 정렬 |
| `/sort site` | 웹사이트 순서 |
| `/open 123456` | 현재 결과 갤러리의 글번호로 본문 조회 |
| `/comments` | 선택한 글의 댓글 조회 |
| `/help` | 클릭해 닫을 수 있는 도움말 |
| `/quit` | UI 종료 |

모든 검색은 입력 문자열을 포함하면 일치하며 영문 대소문자를 구분하지 않습니다.
식별 코드는 공개 `data-uid`, 닉네임은 작성자 표시 이름입니다. `reader`로 `reader123`을 찾을 수 있습니다.
검색 중 상태 줄에 처리한 페이지 수, 초당 페이지 수(p/s), 경과 시간을 표시합니다.
미리보기 이미지의 게시글·닉네임은 화면 설명용 합성 데이터입니다.

## 사용법

갤러리에는 URL의 `id=` 뒤에 있는 코드를 입력합니다. 일반·마이너·미니 갤러리는
사이트에서 제공하는 경로 이동을 따릅니다. 로그인 없이 접근할 수 있는 페이지를 대상으로 합니다.

```shell
dcinside list programming
dcinside list programming --start-page 1 --end-page 3
dcinside list programming --start 1 --end 3 --sort newest
dcinside search programming --title "Python" --start-page 1 --end-page 5
dcinside search programming --user-id example123 --start-page 1 --end-page 5
dcinside search programming --user-id example123 --start 2 --end 5 --sort newest
dcinside search programming --title-content "검색어" --start 1 --end 2
dcinside search programming --nickname "닉네임 일부"
dcinside search programming --comment "댓글 내용 일부"
dcinside post programming 123456
dcinside comments programming 123456
```

`123456`은 예시 글번호입니다. `list` 결과의 실제 글번호를 사용하세요.
각 명령의 `--help`로 옵션을 확인할 수 있습니다.

`list`와 `search`의 시작·끝 페이지는 모두 기본값이 1이며, 끝 페이지도 포함합니다.
예를 들어 3페이지만 조회하려면 `--start-page 3 --end-page 3`을 지정합니다.
요청은 페이지 순서대로 처리하며, 범위 안에서 반복되는 공지 등 같은 글번호는 한 번만 출력합니다.
`--start`는 `--start-page`, `--end`는 `--end-page`의 정식 별칭이며 서로 섞어 사용할 수도 있습니다.
기본값과 페이지 범위 규칙은 동일합니다. `--start 3`만 입력하면 끝 페이지 기본값이 1이므로 오류가 납니다.

`list`와 `search`는 `--sort site`(기본값)로 웹사이트의 행 순서를 유지합니다.
`--sort newest`는 조회 범위를 모두 수집한 후 글번호가 큰 순서로 정렬합니다.
이때 공지도 글번호에 따라 배치되며, 상단 고정 대상이 아닙니다.
최신순 정렬은 지정한 페이지 범위의 결과에만 적용되고 `page` 필드는 원래 수집한 페이지 번호를 유지합니다.

다섯 검색 방식은 모두 대소문자를 구분하지 않는 부분 일치이며, 한 번에 하나를 지정합니다.
`--title-content`는 제목 또는 본문, `--nickname`은 작성자 표시 이름,
`--user-id`는 공개 계정 식별 코드, `--comment`는 댓글·답글 내용을 검색합니다.
`--comment-content`도 `--comment`와 같은 옵션입니다. 댓글 내용 검색 결과는 해당 댓글이 포함된 게시글 목록입니다.
표시 닉네임·IP·글번호·갤러리 코드로 계정 아이디를 추정하지 않습니다.
페이지가 아이디를 공개하지 않는 작성자는 `-`로 표시하고 아이디 검색에서 제외합니다.
검색 범위는 지정한 갤러리의 지정 페이지에 있는 게시글 작성자입니다.

기본 출력은 목록 표와 읽기 쉬운 본문·댓글입니다. 목록 제목은 공백·줄바꿈을 한 줄로 통합하고 남는 너비를 사용합니다.
실제 제목 열의 너비를 넘을 때만 끝을 `…`로 표시합니다. 창을 넓히면 제목 열도 넓어집니다.
JSON과 본문 보기에는 원래 제목 전체를 유지합니다.
말머리 오른쪽에는 `닉네임(식별코드)`를 표시하며 식별 코드가 없으면 닉네임만 표시합니다.
본문 정보에도 말머리 항목이 표시됩니다.
페이지의 전용 말머리 정보를 읽으며, 제목에 직접 입력한 대괄호 문구를 말머리로 추정하지 않습니다.
말머리가 없거나 비어 있으면 `-`로 표시합니다. 공지는 웹사이트의 목록 순서를 그대로 유지합니다.
UI 본문의 이미지는 백그라운드에서 순서대로 다운로드해 흑백 ASCII로 표시합니다.
투명도를 흰 배경 위에 합성한 뒤 RGB 색을 반전하고, 그 결과를 명도·크기·ASCII 문자로 변환합니다.
따라서 투명 영역과 원래 흰색 영역은 어두운 터미널에서 공백으로, 검은 선은 밝은 문자로 보입니다.
터미널 글자 비율과 읽기 영역 너비에 맞추며, 창 크기를 바꾸면 캐시된 원본으로 다시 변환합니다.
같은 이미지의 재다운로드를 줄이기 위해 실행 중 최대 32MB의 메모리 캐시를 사용합니다.
디시인사이드 이미지 서버(`dcinside.com`, `dcinside.co.kr` 및 하위 도메인)의 공개 이미지를 지원합니다.
이미지별 다운로드 한도는 16MB, 해상도 한도는 3,200만 화소, 표시는 최대 120열·100행입니다.
GIF 등 움직이는 이미지는 첫 프레임만 표시합니다. 영상 재생과 외부 이미지 서버는 지원하지 않습니다.
본문 디시콘은 일반 사진보다 작게 표시합니다. 일반 콘은 최대 18열, 사이트가 `bigdccon`으로 표시한
대왕콘은 최대 27열이며, 둘 다 본문 너비를 넘지 않습니다. 사이트의 100px/150px 비율(1.5배)을 따릅니다.
같은 이미지 주소도 표시 크기는 각각 유지합니다. 연속된 디시콘 두 개는 더블콘으로 좌우 순서를 유지해
나란히 표시하며, 각 콘의 대왕 여부를 따로 반영합니다. 좁은 화면에서는 두 콘을 같은 비율로 줄입니다.
댓글 UI에서도 콘 이름 표시와 함께 ASCII 이미지를 자동 로드합니다. 댓글 JSON의 `is_double_dccon`은
두 콘 여부, 개별 `dccons`의 `is_big`과 `url`은 각각 대왕 여부와 이미지 주소입니다.
GIF 콘은 첫 프레임을 표시합니다. MP4 등 동영상 데이터로만 제공되는 콘은 ASCII 변환을 지원하지 않으며,
이름·ID를 유지하고 이미지 자리에는 로드 실패를 표시합니다.
크기를 다시 계산하는 동안 기존 그림을 유지하고, 연속 이미지 완료 알림은 묶어서 갱신합니다.
본문 스크롤바 공간을 항상 확보하여 이미지 로드로 본문 너비가 바뀌는 현상을 줄입니다.
기본 cmd/PowerShell 콘솔에서는 Ctrl+휠을 UI 스크롤 처리 전에 받아
콘솔 자체와 동일한 Windows 글꼴 API로 실제 글자 크기를 변경합니다. 위로 굴리면 확대,
아래로 굴리면 축소하며, 한 단계 1px·범위 6~48px입니다. 현재 콘솔 글꼴과 굵기를 유지하고
레지스트리나 기본 설정 파일은 바꾸지 않습니다. 일반 클릭·휠 스크롤은 그대로 사용할 수 있습니다.
0.4.4부터 글꼴 조회·변경 시 표준 출력 핸들 대신 현재 활성 화면의 `CONOUT$` 핸들을 새로 엽니다.
또한 현재 표시 창과 콘솔 창이 일치하는 실제 기본 콘솔에서만 글꼴 API를 사용합니다.
Windows Terminal 등의 호환 콘솔이 보고하는 고정 글꼴 크기를 화면 배율로 취급하지 않습니다.
Windows Terminal 등에서는 Ctrl을 누르는 동안 마우스 보고와 대체 화면 휠 변환을 잠시 해제해
터미널 기본 확대·축소에 맡기며, 놓으면 마우스 보고를 복구합니다.
글자 크기 변경으로 표시 열 수가 달라지면 ASCII도 해당 너비로 다시 변환합니다.
Ctrl+휠 자체를 지원하지 않거나 비활성화한 터미널에는 확대·축소 기능을 추가하지 않습니다.
Windows Terminal의 기본 동작은 [Microsoft 안내](https://learn.microsoft.com/en-us/windows/terminal/tips-and-tricks)를 참고하세요.

디시콘 배치·크기 확인에 사용한 공식 소스:
[댓글 렌더링](https://gall.dcinside.com/_js/comment.js),
[디시콘 처리](https://gall.dcinside.com/_js/dccon/dccon.js),
[100px/150px 및 더블콘 CSS](https://nstatic.dcinside.com/dc/w/css/common.css).
이미지 실패는 해당 위치에 `로드 실패`로 표시하며 텍스트와 다른 이미지는 계속 읽을 수 있습니다.
CLI `post`와 본문 검색은 이미지 파일을 다운로드하지 않습니다.
댓글은 서버가 반환하는 순서로 조회하며, 페이지가 나뉜 경우 순서대로 가져옵니다.
`댓글돌이`는 `COMMENT_BOY` 등 사이트 광고 구분값으로 조회 결과에서 제외합니다.
실제 사용자가 같은 닉네임을 쓰는 경우 이름만으로 제거하지 않습니다.
답글은 닉네임 앞에 `ㄴ`을 붙입니다. 일반 댓글은 해당 표시 없이 나옵니다.
디시콘은 공개 상세 정보를 조회해 `(패키지명/개별 콘 이름)`으로 표시합니다. 예: `(만두디시콘/인사)`.
이름을 얻지 못하면 확인 가능한 개별 ID·코드를 사용하며, 패키지를 확인할 수 없으면 `디시콘`으로 표시합니다.
디시콘 이름 조회 실패만으로 댓글을 버리지 않으며, 같은 패키지의 정보는 조회 중 재사용합니다.

검색 진행 정보는 CLI에서는 stderr, UI에서는 상태 줄에 표시됩니다. `--json`의 stdout에는 데이터만 출력합니다.
`p/s`는 논리적인 목록 페이지의 초당 완료 개수이며, 페이지 이동에 필요한 추가 HTTP 요청 수와는 다릅니다.
제목+내용·댓글 검색은 지정 범위의 글을 개별 조회하므로 목록 검색보다 오래 걸릴 수 있습니다.
이 단계에서는 처리한 글 수와 `글/s`도 표시합니다. 검색 범위는 검색 결과 페이지가 아닌 지정한 원래 갤러리 페이지입니다.

## 로컬 공개 식별 코드 인덱스 (0.6.7)

특정 갤러리의 최근 공개 게시글 최대 100개를 읽고, 목록에 고정 계정 식별 코드가 공개된 글만 로컬 SQLite에 기록합니다.

```powershell
dcinside review settings
dcinside review settings --max-posts 300
dcinside review update programming
dcinside review list programming
dcinside review user programming example123
dcinside review compare programming aoegame --count 200
dcinside review compare programming aoegame --json
dcinside review watch programming aoegame
```

초기 수집 상한은 100개이며 `review settings --max-posts N`으로 갤러리별 1~1,000,000개 게시글까지 설정할 수 있습니다.
설정은 `%LOCALAPPDATA%\DCInsideCLI\review-settings.json`에 저장됩니다. 매개변수 없이 `review settings`를 실행하면 현재 값을 봅니다.
1,000,000개는 설정 상한이며 수집 성공을 보장하지 않습니다. 최대 50,000페이지까지 확인하며 사이트의 페이지 제한·접근 제한·응답 구조·네트워크 상태에 따라 실제 수집량이 더 적을 수 있고, 큰 범위는 오래 걸릴 수 있습니다. 공개 식별 코드가 표시된 글만 DB에 저장되므로 저장 행 수는 설정한 게시글 상한보다 적을 수 있습니다.

`update`는 공지를 제외하고 설정된 수만큼 최신 게시글을 확인한 뒤, 해당 갤러리의 저장 범위를 한 번에 교체합니다.
공개 식별 코드가 없는 글은 최근 글 범위 계산에는 포함하지만 DB에는 넣지 않습니다.
겹치는 페이지의 중복 글번호는 수집 중 제거하며, DB도 갤러리·글번호 복합 기본키로 중복 행을 막습니다.
반복 갱신은 기존 범위를 교체하므로 같은 글을 누적해 저장하지 않습니다. 네트워크 조회가 실패하면 기존 DB 내용은 유지됩니다.

기본 DB 위치는 `%LOCALAPPDATA%\DCInsideCLI\review.sqlite3`입니다. 각 명령에 `--db 경로`를 주면 다른 SQLite 파일을 사용할 수 있습니다.
`list`와 `user`는 로컬 DB만 조회하며, `user`는 식별 코드를 정확히 일치시킵니다.
DB에는 갤러리 코드, 글번호, 공개된 고닉 식별 코드만 저장합니다. 제목·본문·닉네임·IP·댓글과 수집 시각은 저장하지 않습니다.

`compare 갤러리1 갤러리2`는 갤러리1에서 로컬로 수집한 식별 코드와 갤러리2의 최신 글을 대조합니다.
`--count N`으로 갤러리2에서 확인할 글 수를 지정하며, 생략하면 설정한 최대 수집 글 수를 사용합니다.
결과는 앞뒤 공백을 정리한 식별 코드당 한 행으로 묶습니다. 같은 글번호는 한 번만 표시하며,
갤러리1의 저장 글번호와 갤러리2에서 일치한 모든 글번호·제목을 함께 표시합니다.
갤러리2의 글 내용은 저장하지 않으며, 확인이 필요하면 `dcinside post 갤러리2 글번호`로 읽을 수 있습니다.
식별 코드는 공개된 고닉 코드만 정확히 대조합니다. 유동글 옵션은 없고 유동 식별 정보도 저장하지 않습니다.
비교 결과는 `dcinside review compare programming aoegame --json`처럼 JSON으로 받을 수 있습니다.
신규 글 자동 감시는 `dcinside review watch programming aoegame`으로 실행합니다.
첫 실행은 갤러리2의 현재 최신 글을 기준점으로 저장하고, 그 뒤 새로 올라온 글만 비교합니다.
감시 기준점은 같은 로컬 DB에 갤러리 조합별로 저장되어 재실행 후 이어집니다.
감시는 기본 1초 간격으로 동작하며 `--interval 초`로 바꿀 수 있고 `Ctrl+C`로 끝냅니다.
매 주기에는 최신 목록 첫 페이지만 확인합니다. 새 글이 없으면 추가 페이지나 본문을 요청하지 않습니다.
새 글이 감지되면 공개 목록에 나온 글번호·식별 코드·제목만 대조하고, 한 번에 새 글이 첫 페이지 분량을 넘은 경우에만 기준 글번호까지 필요한 목록 페이지를 더 읽습니다. 본문과 댓글은 가져오지 않습니다.
한 회차에서 5,000페이지 또는 100,000개 새 글 한도를 넘으면 기준점을 갱신하지 않습니다.
`watch --json`은 시작 이벤트와 일치 결과를 한 줄에 JSON 하나씩(JSON Lines) 출력하고, 조회 오류는 `poll_error` 이벤트로 알립니다.

## JSON과 종료 코드

각 조회 명령 뒤에 `--json`을 붙이면 전체 텍스트를 JSON으로 출력합니다.

```shell
dcinside list programming --json
dcinside search programming --user-id example123 --json
dcinside post programming 123456 --json
dcinside comments programming 123456 --json
dcinside review compare programming aoegame --json
dcinside review watch programming aoegame --json
```

목록·검색 결과는 다음 형태의 배열입니다. `post_id`와 `page`는 정수이며,
식별할 수 없는 `user_id`와 말머리가 없는 `subject`는 `null`입니다. 결과가 없으면 빈 배열 `[]`입니다.
`review compare --json`은 식별 코드마다 한 항목을 반환합니다. 항목은 `source_gallery`, `source_post_ids`,
`target_gallery`, `user_id`, `target_posts`를 가집니다. `target_posts`는 `{ "post_id": 번호, "title": "제목" }` 객체 배열입니다.
`review watch --json`은 한 줄마다 `watch_started`, `match`, `poll_error` 중 하나의 JSON 객체를 출력하는 JSON Lines 형식입니다.

```json
[
  {"page": 1, "post_id": 123456, "title": "예시 제목", "user_id": "example123", "subject": "정보", "author": "닉네임"},
  {"page": 1, "post_id": 123455, "title": "다른 글", "user_id": null, "subject": null, "author": "익명"}
]
```

본문 결과는 `post_id`, `title`, `subject`, `author`, `user_id`, `time`, `views`,
`comment_count`, `upvotes`, `downvotes`, `member_upvotes`, `content`, `content_blocks`, `source_url`을 가진 객체입니다.
`content`는 검색용 텍스트이며, `content_blocks`는 본문 순서대로
`{"type":"text","text":"문장"}` 또는 `{"type":"image","url":"이미지 주소"}`를 담습니다.
`source_url`은 실제 본문 URL입니다. JSON에 이미지 바이너리나 ASCII 그림을 넣지 않습니다.
페이지에 없는 말머리·통계·작성일은 `null`입니다. 날짜 문자열은 사이트 표시값을 유지합니다.
본문의 `[일반]` 같은 말머리는 바깥 대괄호를 제거해 목록과 같은 `일반`으로 반환합니다.
댓글 결과는 `author`, `text`, `comment_id`, `parent_comment_id`, `is_reply`, `dccons` 필드를 가진 배열입니다.
닉네임 원본 `author`에는 `ㄴ`을 넣지 않으며, 화면에서만 `is_reply`에 따라 붙입니다.
`parent_comment_id`는 답글의 대상 댓글 번호이며, 게시글 번호와 구분합니다. 확인할 수 없는 번호는 `null`입니다.
`dccons`에는 `package_name`, `name`, 개별 숫자 `id`, `package_id`, 이미지 식별 `code`를 제공합니다.

오류 메시지는 표준 오류(stderr), 조회 데이터는 표준 출력(stdout)으로 보냅니다.
연결 및 읽기 제한 시간은 요청당 20초입니다. 삭제·비공개·접근 제한과 페이지 구조 변경은
관련 오류 메시지로 알리며, 전체 범위를 가져오지 못한 조회에 부분 결과를 성공으로 출력하지 않습니다.

| 종료 코드 | 의미 |
| --- | --- |
| 0 | 조회 성공, 결과 없음 포함 |
| 1 | 연결·접근·응답 파싱 오류 |
| 2 | 잘못된 인자 |
| 130 | 사용자 중단 |

## 라이선스와 구현

이 저장소의 프로젝트 원본 코드는 MIT License로 제공됩니다. 자세한 조건은 [LICENSE](LICENSE)를 확인하세요.
프로젝트의 원본 코드는 `argparse`, Textual, `requests`, BeautifulSoup와 lxml을 사용해 읽기 기능을 구현합니다.

공개 배포본에는 `dobidugi/dcinside-python3-api`의 소스 파일을 포함하지 않습니다.
런타임 패키지는 `pyproject.toml`에 의존성으로 선언되어 있으며 저장소에 복사·번들링하지 않습니다.
각 패키지의 라이선스와 고지는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)를 확인하세요.

이 도구는 디시인사이드와 제휴하거나 공식 승인된 제품이 아닙니다.
댓글 조회는 공개 댓글을 읽는 사이트의 `/board/comment/` 경로를 사용합니다.
로그인·작성·수정·삭제·추천 기능은 포함하지 않습니다. 공개 HTML이나 응답 구조가 바뀌면
조회 기능이 영향을 받을 수 있습니다.

## 개발 확인

```shell
python -m unittest discover -s tests -v
```

테스트는 합성 HTML과 모의 세션을 사용하며 외부 사이트에 요청하지 않습니다.

