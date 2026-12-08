      ******************************************************************
      *  OMF STANDARD IBM MQ GET MESSAGE OPTIONS COPYBOOK (CMQGMOV)
      ******************************************************************
           05  MQGMO-STRUCID           PIC X(4) VALUE "GMO ".
           05  MQGMO-VERSION           PIC S9(9) BINARY VALUE 1.
           05  MQGMO-OPTIONS           PIC S9(9) BINARY VALUE 0.
           05  MQGMO-WAITINTERVAL      PIC S9(9) BINARY VALUE 0.
           05  MQGMO-SIGNAL1           PIC S9(9) BINARY VALUE 0.
           05  MQGMO-SIGNAL2           PIC S9(9) BINARY VALUE 0.
           05  MQGMO-RESOLVEDQNAME     PIC X(48) VALUE SPACES.
           05  MQGMO-MATCHOPTIONS      PIC S9(9) BINARY VALUE 3.
           05  MQGMO-GROUPSTATUS       PIC X(1) VALUE " ".
           05  MQGMO-SEGMENTSTATUS     PIC X(1) VALUE " ".
           05  MQGMO-SEGMENTATION      PIC X(1) VALUE " ".
           05  MQGMO-MSGHANDLE         PIC S9(18) BINARY VALUE 0.

