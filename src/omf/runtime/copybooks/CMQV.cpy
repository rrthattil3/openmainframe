      ******************************************************************
      *  OMF STANDARD IBM MQ CONSTANTS COPYBOOK (CMQV)
      ******************************************************************
           05  MQCC-OK                 PIC S9(9) BINARY VALUE 0.
           05  MQCC-WARNING            PIC S9(9) BINARY VALUE 1.
           05  MQCC-FAILED             PIC S9(9) BINARY VALUE 2.
           05  MQCC-UNKNOWN            PIC S9(9) BINARY VALUE -1.

           05  MQRC-NONE               PIC S9(9) BINARY VALUE 0.
           05  MQRC-NO-MSG-AVAILABLE   PIC S9(9) BINARY VALUE 2033.
           05  MQRC-Q-FULL             PIC S9(9) BINARY VALUE 2053.
           05  MQRC-UNKNOWN-OBJECT-NAME PIC S9(9) BINARY VALUE 2085.

           05  MQOT-Q                  PIC S9(9) BINARY VALUE 1.
           05  MQOT-NAMELIST           PIC S9(9) BINARY VALUE 2.
           05  MQOT-PROCESS            PIC S9(9) BINARY VALUE 3.
           05  MQOT-STORAGE-CLASS      PIC S9(9) BINARY VALUE 4.
           05  MQOT-AUTH-INFO          PIC S9(9) BINARY VALUE 5.
           05  MQOT-TOPIC              PIC S9(9) BINARY VALUE 8.

           05  MQOO-INPUT-AS-Q-DEF     PIC S9(9) BINARY VALUE 1.
           05  MQOO-INPUT-SHARED       PIC S9(9) BINARY VALUE 2.
           05  MQOO-INPUT-EXCLUSIVE    PIC S9(9) BINARY VALUE 4.
           05  MQOO-BROWSE             PIC S9(9) BINARY VALUE 8.
           05  MQOO-OUTPUT             PIC S9(9) BINARY VALUE 16.
           05  MQOO-INQUIRE            PIC S9(9) BINARY VALUE 32.
           05  MQOO-SET                PIC S9(9) BINARY VALUE 64.
           05  MQOO-SAVE-ALL-CONTEXT   PIC S9(9) BINARY VALUE 128.
           05  MQOO-PASS-IDENTITY-CONTEXT PIC S9(9) BINARY VALUE 256.
           05  MQOO-PASS-ALL-CONTEXT   PIC S9(9) BINARY VALUE 512.
           05  MQOO-SET-IDENTITY-CONTEXT PIC S9(9) BINARY VALUE 1024.
           05  MQOO-SET-ALL-CONTEXT    PIC S9(9) BINARY VALUE 2048.
           05  MQOO-ALTERNATE-USER-AUTHORITY
                                       PIC S9(9) BINARY VALUE 4096.
           05  MQOO-FAIL-IF-QUIESCING  PIC S9(9) BINARY VALUE 8192.

           05  MQPMO-SYNCPOINT         PIC S9(9) BINARY VALUE 2.
           05  MQPMO-NO-SYNCPOINT      PIC S9(9) BINARY VALUE 4.
           05  MQPMO-DEFAULT-CONTEXT   PIC S9(9) BINARY VALUE 32.
           05  MQPMO-FAIL-IF-QUIESCING PIC S9(9) BINARY VALUE 8192.
           05  MQPMO-NONE              PIC S9(9) BINARY VALUE 0.

           05  MQGMO-WAIT              PIC S9(9) BINARY VALUE 1.
           05  MQGMO-NO-WAIT           PIC S9(9) BINARY VALUE 0.
           05  MQGMO-SYNCPOINT         PIC S9(9) BINARY VALUE 2.
           05  MQGMO-NO-SYNCPOINT      PIC S9(9) BINARY VALUE 4.
           05  MQGMO-BROWSE-FIRST      PIC S9(9) BINARY VALUE 16.
           05  MQGMO-BROWSE-NEXT       PIC S9(9) BINARY VALUE 32.
           05  MQGMO-ACCEPT-TRUNCATED-MSG PIC S9(9) BINARY VALUE 64.
           05  MQGMO-FAIL-IF-QUIESCING PIC S9(9) BINARY VALUE 8192.
           05  MQGMO-CONVERT           PIC S9(9) BINARY VALUE 16384.

           05  MQFMT-STRING            PIC X(8) VALUE "MQSTR   ".
           05  MQFMT-NONE              PIC X(8) VALUE "        ".
           05  MQMI-NONE               PIC X(24) VALUE LOW-VALUES.
           05  MQCI-NONE               PIC X(24) VALUE LOW-VALUES.
           05  MQCO-NONE               PIC S9(9) BINARY VALUE 0.

           05  MQMT-REPLY              PIC S9(9) BINARY VALUE 2.
           05  MQPER-NOT-PERSISTENT    PIC S9(9) BINARY VALUE 0.
           05  MQCCSI-Q-MGR            PIC S9(9) BINARY VALUE 0.
