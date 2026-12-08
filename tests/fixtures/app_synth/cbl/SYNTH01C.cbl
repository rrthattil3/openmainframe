       IDENTIFICATION DIVISION.
       PROGRAM-ID. SYNTH01C.
       ENVIRONMENT DIVISION.
       INPUT-OUTPUT SECTION.
       FILE-CONTROL.
           SELECT OUT-FILE ASSIGN TO SYNOUT
                  ORGANIZATION IS LINE SEQUENTIAL
                  FILE STATUS IS WS-OUT-STATUS.
       DATA DIVISION.
       FILE SECTION.
       FD  OUT-FILE.
       01  OUT-REC.
           05  OUT-ID                 PIC X(10).
           05  OUT-STATUS             PIC X(10).
           05  OUT-TIMESTAMP          PIC X(20).

       WORKING-STORAGE SECTION.
       01  WS-OUT-STATUS              PIC X(2) VALUE "00".
       01  WS-WAIT-TIME               PIC 9(8) COMP VALUE 5.
       01  WS-COUNT                   PIC 9(4) VALUE 0.

       COPY SYNDATA.

       PROCEDURE DIVISION.
       0000-MAIN.
           DISPLAY "SYNTH01C BATCH TEST PROGRAM STARTED."
           OPEN OUTPUT OUT-FILE.
           IF WS-OUT-STATUS NOT = "00"
               DISPLAY "ERROR OPENING OUT-FILE: " WS-OUT-STATUS
               MOVE 8 TO RETURN-CODE
               GOBACK
           END-IF.

           CALL 'MVSWAIT' USING WS-WAIT-TIME.

           MOVE "SYN0000001" TO OUT-ID.
           MOVE "SUCCESS   " TO OUT-STATUS.
           MOVE "2026-11-17 12:00:00 " TO OUT-TIMESTAMP.
           WRITE OUT-REC.

           CLOSE OUT-FILE.
           DISPLAY "SYNTH01C COMPLETED SUCCESSFULLY."
           MOVE 0 TO RETURN-CODE.
           GOBACK.

