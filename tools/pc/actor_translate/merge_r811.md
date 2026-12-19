# R811 newactors.db -> actor_ko_master.db 병합 (2026-12-19)

- 입력: 집 PC newactors.db (want 16,099 / found / person 15,485 / names / bio 5,974 / wiki)
- found.method photo·work 만 넣음 (many 21, none 574 제외). already_in_db 11 = 기존 tmdb 에 Plex 이름 별칭만 (source=plex_name_r811)
- actors 행: source_name = Plex 이름, source_name_normalized = 영숫자만 소문자, korean_name = names.ko (빈 102명은 TMDB 영문 이름),
  original_name = TMDB name, match_method = plex_photo_r811 / plex_work_r811, biography_source = tmdb_en_translategemma12b(성공) / deferred(번역 실패 65) / none(영문 소개 없음)
- 이름 고침: Danny Bowien 대니 보위엔, ChoiIl-soon 최일순, David Ganly 데이비드 갠리
- 별칭: source_name, original_name, korean_name, wikidata_ko_name, also_known_as(30개까지)
- 결과: actors 23,164 -> 38,649 / alias 100,417 -> 142,649 / 71,774,208 bytes / sha256 2de0547a24b447c6...
- 게시: PKM-Ratings actor-db b8ba40ae, Plexkm.KM/actor/manifest.json
