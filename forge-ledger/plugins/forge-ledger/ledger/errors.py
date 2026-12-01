"""서비스 종류와 무관한 오류 계층."""


class ServiceError(Exception):
    """서비스 요청 실패."""


class AuthError(ServiceError):
    """인증 또는 권한 실패."""


class UnavailableError(ServiceError):
    """서비스 연결 실패."""


class ConflictError(ServiceError):
    """수정 충돌."""


class DuplicateError(ServiceError):
    """중복 항목."""

    existing_id: str


class UnsupportedError(ServiceError):
    """지원하지 않는 기능."""


class WorklogProjectMissing(ServiceError):
    """작업 일지 프로젝트가 없음."""
