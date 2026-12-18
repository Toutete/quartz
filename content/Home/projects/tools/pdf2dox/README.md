# Overleaf → Word

Overleaf에서 내려받은 소스 ZIP을 Optica 학회 서식의 편집 가능한 Word 문서로 변환합니다. 변환은 로컬에서 처리하며 ZIP 파일을 업로드하거나 LaTeX를 컴파일할 필요가 없습니다.

## Windows에서 사용하기

1. 64비트 Python을 설치한 상태에서 **Start Overleaf to Word.cmd**를 더블클릭합니다. 첫 실행 시 이 폴더에 가상 환경을 만들고 Pandoc을 포함한 변환 패키지를 설치합니다.
2. **ZIP 선택…**을 누르면 이 프로그램 폴더의 **source** 폴더가 열립니다. Overleaf 소스 ZIP을 고르고, 메인 파일 후보가 여러 개이면 **메인 LaTeX** 목록에서 선택합니다.
3. **Word로 변환**을 누르면 기본적으로 이 프로그램 폴더의 **output** 폴더에 저장합니다. **위치 선택…**에서 저장 위치를 바꿀 수 있습니다. 완료 후 **Word 파일 열기**로 결과를 확인합니다.

처음 한 번 .cmd로 설치한 뒤에는 편집기에서 tex2docx_gui.py를 직접 실행해도 변환 전용 Python 환경이 선택됩니다. 변환에 실패하면 **변환 로그** 창이 자동으로 열립니다. **로그 복사**로 오류 내용을 복사할 수 있습니다.

**추가 설정**에서 Overleaf 컴파일 결과의 .aux, BibTeX의 .bbl, 사용자 Word 서식 .docx를 지정할 수 있습니다. ZIP 안에 메인 파일과 이름이 같은 .aux 또는 .bbl이 있거나 output.aux 또는 output.bbl이 있으면 자동으로 읽습니다.

- .aux에 기록된 그림·표·수식·섹션의 레이블 번호를 읽습니다. 파일이 없으면 소스 순서로 계산합니다.
- 소스의 thebibliography 목록 또는 BibTeX .bbl로 참고문헌을 구성합니다. .bib만 있는 경우 인용이 처음 나타나는 순서로 숫자를 붙입니다. BibTeX 원고의 PDF와 인용 번호를 맞추려면 PDF를 만든 동일한 컴파일의 .aux와 .bbl을 사용합니다.
- 식을 Word 수식으로 변환합니다. equation, align, gather, multline을 처리하며 일부 긴 식은 연산자 경계에서 줄을 나눕니다.
- PNG, JPEG, PDF 그림을 넣고 너비와 높이 옵션을 반영합니다. tabular로 구성한 그림 패널은 한 행에 유지합니다. PDF 그림은 해상도를 높인 PNG로 넣으며 page 옵션으로 페이지를 선택할 수 있습니다.

기본 Word 서식은 Optica 학회 형식에 맞추어 생성됩니다. 프로그램 폴더에 **optica_reference.docx**를 두면 해당 서식을 사용합니다. 그림은 본문 소스의 위치에 삽입되고 Word가 페이지를 다시 나눕니다. LaTeX의 페이지별 그림 위치와 패키지 전용 매크로, 그림 자르기·회전 옵션 등은 수동 조정이 필요할 수 있습니다. 변환 중 읽지 못한 수식이나 참조는 GUI 로그에 표시됩니다.

## 명령행에서 사용하기

첫 실행으로 패키지를 설치한 뒤, 이 폴더에서 PowerShell로 실행합니다.

    .\.venv\Scripts\python.exe tex2docx.py "Overleaf.zip" -o "원고.docx"
    .\.venv\Scripts\python.exe tex2docx.py main.tex --aux main.aux --bbl main.bbl

ZIP 내부 메인 파일을 지정하려면 '--main 폴더/main.tex', 별도 Word 서식을 쓰려면 '--ref 서식.docx'를 추가합니다. tex2docx.py를 인수 없이 실행해도 GUI가 열립니다.
