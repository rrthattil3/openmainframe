      ******************************************************************
      *  OMF STANDARD IBM MQ TRIGGER MESSAGE COPYBOOK (CMQTMV)
      ******************************************************************
           05  MQTMC-STRUCID           PIC X(4) VALUE "TM  ".
           05  MQTMC-VERSION           PIC S9(9) BINARY VALUE 1.
           05  MQTMC-QNAME             PIC X(48) VALUE SPACES.
           05  MQTMC-PROCESSNAME       PIC X(48) VALUE SPACES.
           05  MQTMC-TRIGGERDATA       PIC X(64) VALUE SPACES.
           05  MQTMC-APPLTYPE          PIC S9(9) BINARY VALUE 0.
           05  MQTMC-APPLID            PIC X(256) VALUE SPACES.
           05  MQTMC-ENVDATA           PIC X(128) VALUE SPACES.
           05  MQTMC-USERDATA          PIC X(128) VALUE SPACES.
