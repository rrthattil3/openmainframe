      ******************************************************************
      *  OMF STANDARD IBM MQ MESSAGE DESCRIPTOR V2 COPYBOOK (CMQMD2V)
      ******************************************************************
           05  MQMD.
               10  MQMD-STRUCID            PIC X(4) VALUE "MD  ".
               10  MQMD-VERSION            PIC S9(9) BINARY VALUE 2.
               10  MQMD-REPORT             PIC S9(9) BINARY VALUE 0.
               10  MQMD-MSGTYPE            PIC S9(9) BINARY VALUE 8.
               10  MQMD-EXPIRY             PIC S9(9) BINARY VALUE -1.
               10  MQMD-FEEDBACK           PIC S9(9) BINARY VALUE 0.
               10  MQMD-ENCODING           PIC S9(9) BINARY VALUE 546.
               10  MQMD-CODEDCHARSETID     PIC S9(9) BINARY VALUE 0.
               10  MQMD-FORMAT             PIC X(8) VALUE "        ".
               10  MQMD-PRIORITY           PIC S9(9) BINARY VALUE 0.
               10  MQMD-PERSISTENCE        PIC S9(9) BINARY VALUE 0.
               10  MQMD-MSGID              PIC X(24) VALUE LOW-VALUES.
               10  MQMD-CORRELID           PIC X(24) VALUE LOW-VALUES.
               10  MQMD-BACKOUTCOUNT       PIC S9(9) BINARY VALUE 0.
               10  MQMD-REPLYTOQ           PIC X(48) VALUE SPACES.
               10  MQMD-REPLYTOQMGR        PIC X(48) VALUE SPACES.
               10  MQMD-USERIDENTIFIER     PIC X(12) VALUE SPACES.
               10  MQMD-ACCOUNTINGTOKEN    PIC X(32) VALUE LOW-VALUES.
               10  MQMD-APPLIDENTITYDATA   PIC X(32) VALUE SPACES.
               10  MQMD-PUTAPPLTYPE        PIC S9(9) BINARY VALUE 0.
               10  MQMD-PUTAPPLNAME        PIC X(28) VALUE SPACES.
               10  MQMD-PUTDATE            PIC X(8)  VALUE SPACES.
               10  MQMD-PUTTIME            PIC X(8)  VALUE SPACES.
               10  MQMD-APPLORIGINDATA     PIC X(4)  VALUE SPACES.
               10  MQMD-GROUPID            PIC X(24) VALUE LOW-VALUES.
               10  MQMD-MSGSEQNUMBER       PIC S9(9) BINARY VALUE 1.
               10  MQMD-OFFSET             PIC S9(9) BINARY VALUE 0.
               10  MQMD-MSGFLAGS           PIC S9(9) BINARY VALUE 0.
               10  MQMD-ORIGINALLENGTH     PIC S9(9) BINARY VALUE -1.
