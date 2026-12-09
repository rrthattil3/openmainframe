      ******************************************************************
      *  OMF STANDARD IBM MQ TRIGGER MESSAGE COPYBOOK (CMQTMV)
      *  Compatible stub (same structure as CMQTML).
      ******************************************************************
           05  MQTM-STRUCID            PIC X(4) VALUE "TM  ".
           05  MQTM-VERSION            PIC S9(9) BINARY VALUE 1.
           05  MQTM-QNAME              PIC X(48) VALUE SPACES.
           05  MQTM-PROCESSNAME        PIC X(48) VALUE SPACES.
           05  MQTM-TRIGGERDATA        PIC X(64) VALUE SPACES.
           05  MQTM-APPLTYPE           PIC S9(9) BINARY VALUE 0.
           05  MQTM-APPLID             PIC X(256) VALUE SPACES.
           05  MQTM-ENVRDATA           PIC X(128) VALUE SPACES.
           05  MQTM-USERDATA           PIC X(128) VALUE SPACES.
