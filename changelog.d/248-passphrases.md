### Changed
- **Passphrases are accepted** (#248). Passwords no longer need a capital, a
  lower-case letter and a digit. As NIST SP 800-63B recommends, the rule is
  now length: at least `[security] min_password_length` characters, 12 by
  default, and up to bcrypt's 72 bytes. A password containing the username
  (four letters or more) or made of fewer than five different characters is
  still refused. The add-user form says so.
