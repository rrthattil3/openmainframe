      ******************************************************************
      *  OMF STANDARD IBM MQ TRIGGER MESSAGE COPYBOOK (CMQTML)
      ******************************************************************
           05  MQTM.
               10  MQTM-STRUCID            PIC X(4) VALUE "TM  ".
               10  MQTM-VERSION            PIC S9(9) BINARY VALUE 1.
               10  MQTM-QNAME              PIC X(48) VALUE SPACES.
               10  MQTM-PROCESSNAME        PIC X(48) VALUE SPACES.
               10  MQTM-TRIGGERDATA        PIC X(64) VALUE SPACES.
               10  MQTM-APPLTYPE           PIC S9(9) BINARY VALUE 0.
               10  MQTM-APPLID             PIC X(256) VALUE SPACES.
               10  MQTM-ENVRDATA           PIC X(128) VALUE SPACES.
