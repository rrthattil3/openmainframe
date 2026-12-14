      ******************************************************************
      *  OMF STANDARD IBM MQ TRIGGER MESSAGE V2 COPYBOOK (CMQTMC2V)
      ******************************************************************
           05  MQTMC2.
               10  MQTMC2-STRUCID            PIC X(4) VALUE "TMC ".
               10  MQTMC2-VERSION            PIC S9(9) BINARY VALUE 2.
               10  MQTMC2-QNAME              PIC X(48) VALUE SPACES.
               10  MQTMC2-PROCESSNAME        PIC X(48) VALUE SPACES.
               10  MQTMC2-TRIGGERDATA        PIC X(64) VALUE SPACES.
               10  MQTMC2-APPLTYPE           PIC S9(9) BINARY VALUE 0.
               10  MQTMC2-APPLID             PIC X(256) VALUE SPACES.
               10  MQTMC2-ENVRDATA           PIC X(128) VALUE SPACES.
               10  MQTMC2-USERDATA           PIC X(128) VALUE SPACES.
