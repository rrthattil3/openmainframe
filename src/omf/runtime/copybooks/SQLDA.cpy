      ******************************************************************
      *  OMF SQL DESCRIPTOR AREA (SQLDA)
      *
      *  Staged ahead of the GnuCOBOL system SQLDA, whose SQLNAMEL clause
      *  ("PIC USAGE BINARY-SHORT") is not valid COBOL. This copybook is a
      *  structural compatibility definition for EXEC SQL INCLUDE SQLDA.
      *  It does not implement dynamic descriptor execution.
      ******************************************************************
       01  SQLDA.
           03  SQLDAID            PIC X(8) VALUE "SQLDA  ".
           03  SQLDABC            PIC S9(9) COMP VALUE 0.
           03  SQLN               PIC S9(4) COMP VALUE 0.
           03  SQLD               PIC S9(4) COMP VALUE 0.
           03  SQLVAR OCCURS 1 TIMES.
               05  SQLTYPE         PIC S9(4) COMP.
               05  SQLLEN          PIC S9(4) COMP.
               05  FILLER          PIC X(4).
               05  SQLDATA         USAGE POINTER.
               05  SQLIND          USAGE POINTER.
               05  SQLNAME.
                   07  SQLNAMEL    PIC S9(4) COMP.
                   07  SQLNAMEC    PIC X(30).
