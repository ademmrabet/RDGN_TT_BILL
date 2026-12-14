\getenv app_password TTBILL_APP_PASSWORD
CREATE ROLE ttbill_app LOGIN PASSWORD :'app_password';
GRANT USAGE, CREATE ON SCHEMA public TO ttbill_app;
