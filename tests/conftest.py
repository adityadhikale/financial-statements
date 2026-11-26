import os
import sys

# Tests must not depend on the owner's job rules (input/user_rules.json)
os.environ["AI_CA_USER_RULES"] = os.path.join(os.path.dirname(__file__), "no_user_rules.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
