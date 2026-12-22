import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .db import get_db
from .models import AuditLog, User
from .security import decode_token

bearer = HTTPBearer(auto_error=False)


def current_user(
    cred: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
) -> User:
    if cred is None:
        raise HTTPException(401, "Not authenticated")
    try:
        payload = decode_token(cred.credentials)
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired token")
    if "sub" not in payload:  # e.g. a media-stream token must never act as a login
        raise HTTPException(401, "Invalid token")
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.is_active:
        raise HTTPException(401, "User inactive")
    return user


def require_roles(*roles: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, f"Requires role: {', '.join(roles)}")
        return user

    return dep


# Role groups (SRS section 4)
READ = require_roles("owner", "editor", "producer", "viewer")
EDIT = require_roles("owner", "editor")  # topics, research, scripts
PRODUCE = require_roles("owner", "editor", "producer")  # assets, voiceovers, renders (SRS section 4)
APPROVE = require_roles("owner", "editor")
ADMIN = require_roles("owner")


def audit(db: Session, user: User | None, action: str, entity: str, entity_id: int | None = None, **detail):
    db.add(AuditLog(user_id=user.id if user else None, action=action, entity=entity, entity_id=entity_id, detail=detail))
