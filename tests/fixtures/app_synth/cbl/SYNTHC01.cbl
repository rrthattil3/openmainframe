       IDENTIFICATION DIVISION.
       PROGRAM-ID. SYNTHC01.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01  WS-TRANID                  PIC X(4) VALUE "SY01".
       01  WS-MAP-DATA.
           05  WS-MAP-OUT             PIC X(100) VALUE SPACES.
       01  WS-RESP                    PIC S9(8) COMP VALUE 0.

       LINKAGE SECTION.
       01  DFHCOMMAREA.
           05  COMM-TEXT              PIC X(50).

       PROCEDURE DIVISION USING DFHEIBLK DFHCOMMAREA.
       0000-MAIN.
           IF EIBCALEN = 0
               MOVE "WELCOME TO SYNTHETIC ONLINE APP" TO WS-MAP-OUT
               EXEC CICS SEND
                         MAP('SYNTP01')
                         MAPSET('SYNTMAP')
                         FROM(WS-MAP-OUT)
                         ERASE
               END-EXEC
               MOVE "SESSION_INIT" TO COMM-TEXT
           ELSE
               EXEC CICS RECEIVE
                         MAP('SYNTP01')
                         MAPSET('SYNTMAP')
                         INTO(WS-MAP-OUT)
                         RESP(WS-RESP)
               END-EXEC
               MOVE "SESSION_CONTINUE" TO COMM-TEXT
           END-IF.

           EXEC CICS RETURN
                     TRANSID(WS-TRANID)
                     COMMAREA(DFHCOMMAREA)
                     LENGTH(LENGTH OF DFHCOMMAREA)
           END-EXEC.
           GOBACK.

