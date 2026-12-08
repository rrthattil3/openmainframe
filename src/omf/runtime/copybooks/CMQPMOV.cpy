      ******************************************************************
      *  OMF STANDARD IBM MQ PUT MESSAGE OPTIONS COPYBOOK (CMQPMOV)
      ******************************************************************
           05  MQPMO-STRUCID           PIC X(4) VALUE "PMO ".
           05  MQPMO-VERSION           PIC S9(9) BINARY VALUE 1.
           05  MQPMO-OPTIONS           PIC S9(9) BINARY VALUE 0.
           05  MQPMO-TIMEOUT           PIC S9(9) BINARY VALUE -1.
           05  MQPMO-CONTEXT           PIC S9(9) BINARY VALUE 0.
           05  MQPMO-KNOWNPHYSICALQNAME PIC X(48) VALUE SPACES.
           05  MQPMO-SYNCPNT           PIC S9(9) BINARY VALUE 0.

