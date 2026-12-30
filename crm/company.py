import os
import re

NAME = os.getenv("CRM_COMPANY_NAME", "CVIT").strip()
COMPANY = os.getenv("CRM_COMPANY_ID", "cvit").strip()
if not 1 <= len(NAME) <= 64 or not re.fullmatch("[a-z0-9_-]{1,64}", COMPANY):
    raise ValueError("Check CRM_COMPANY_ID and CRM_COMPANY_NAME")
