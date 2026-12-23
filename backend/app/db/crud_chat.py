import json
from typing import List, Optional, Any
from sqlalchemy import delete, update
from sqlalchemy.orm import Session
from app.db.models import (
    AgentApproval,
    AgentCheckpoint,
    AgentCheckpointBlob,
    AgentCheckpointWrite,
    Conversation,
    Message,
    UserMemory,
)


# Status of an approval that was open when its saved state was discarded by a migration.
RETIRED_BY_UPGRADE = "retired_by_upgrade"


def delete_checkpoints(db: Session, thread_id: str) -> None:
    """Delete a conversation's saved agent state. The caller commits."""
    for model in (AgentCheckpointWrite, AgentCheckpointBlob, AgentCheckpoint):
        db.execute(delete(model).where(model.thread_id == thread_id))


def lock_conversation(db: Session, conversation_id: int, user_id: int, thread_id: Optional[str] = None) -> bool:
    """Check that a conversation still exists and keep it from being deleted until commit.

    Pass thread_id when continuing earlier work: ids can be reused, thread ids cannot.
    An update is used because SQLite has no SELECT ... FOR UPDATE.
    """
    statement = update(Conversation).where(
        Conversation.id == conversation_id, Conversation.user_id == user_id
    )
    if thread_id is not None:
        statement = statement.where(Conversation.thread_id == thread_id)
    locked = db.execute(statement.values(title=Conversation.title, updated_at=Conversation.updated_at)
                        .execution_options(synchronize_session=False))
    return locked.rowcount == 1


class ChatCRUD:
    @staticmethod
    def create_conversation(db: Session, user_id: int, title: str) -> Conversation:
        db_conv = Conversation(user_id=user_id, title=title)
        db.add(db_conv)
        db.commit()
        db.refresh(db_conv)
        return db_conv

    @staticmethod
    def start_turn(
        db: Session, user_id: int, message: str, conversation_id: Optional[int], thread_id: Optional[str]
    ) -> Optional[tuple[int, str, bool]]:
        """Save a user message, creating the conversation if needed, in one transaction.

        Returns its id, its thread id and whether an open approval was retired, or
        None if the conversation has been deleted.
        """
        if conversation_id is None:
            conversation = Conversation(user_id=user_id, title=message[:30] + ("..." if len(message) > 30 else ""))
            db.add(conversation)
            db.flush()
            conversation_id, thread_id = conversation.id, conversation.thread_id
        elif not lock_conversation(db, conversation_id, user_id, thread_id):
            db.rollback()
            return None
        retired = ChatCRUD.supersede_approvals(db, conversation_id)
        db.add(Message(conversation_id=conversation_id, role="user", content=message))
        db.commit()
        return conversation_id, thread_id, retired

    @staticmethod
    def get_conversation(db: Session, conversation_id: int) -> Optional[Conversation]:
        return db.query(Conversation).filter(Conversation.id == conversation_id).first()

    @staticmethod
    def get_conversations_for_user(db: Session, user_id: int) -> List[Conversation]:
        return db.query(Conversation).filter(
            Conversation.user_id == user_id
        ).order_by(Conversation.created_at.desc(), Conversation.id.desc()).all()

    @staticmethod
    def get_messages_for_conversation(db: Session, conversation_id: int) -> List[Message]:
        return db.query(Message).filter(
            Message.conversation_id == conversation_id
        ).order_by(Message.created_at.asc(), Message.id.asc()).all()

    @staticmethod
    def delete_conversation(db: Session, conversation_id: int, user_id: int) -> bool:
        if not lock_conversation(db, conversation_id, user_id):
            db.rollback()
            return False
        conv = db.get(Conversation, conversation_id)
        delete_checkpoints(db, conv.thread_id)
        db.execute(delete(AgentApproval).where(AgentApproval.conversation_id == conversation_id))
        # Memories belong to the user and outlive the conversation they came from.
        db.execute(update(UserMemory).where(UserMemory.source_conversation_id == conversation_id)
                   .values(source_conversation_id=None))
        db.delete(conv)
        db.commit()
        return True

    @staticmethod
    def purge_if_deleted(db: Session, thread_id: str) -> None:
        """Remove state written by a reply that outlived its conversation."""
        if db.query(Conversation.id).filter(Conversation.thread_id == thread_id).first() is None:
            delete_checkpoints(db, thread_id)
            db.commit()

    @staticmethod
    def create_approval(
        db: Session,
        action_id: str,
        conversation_id: int,
        thread_id: str,
        user_id: int,
        tool_name: str,
        tier: int,
        parameters: Any,
        rationale: str,
        diff: Optional[str] = None,
        model_used: Optional[str] = None,
    ) -> None:
        """Record the one open approval of a conversation. A used id is never reopened."""
        if not lock_conversation(db, conversation_id, user_id, thread_id):
            raise LookupError("Conversation no longer exists")
        ChatCRUD.supersede_approvals(db, conversation_id)
        approval = AgentApproval(
            id=action_id,
            conversation_id=conversation_id,
            user_id=user_id,
            tool_name=tool_name,
            tier=tier,
            parameters=json.dumps(parameters) if isinstance(parameters, (dict, list)) else str(parameters),
            rationale=rationale,
            diff=diff,
            model_used=model_used,
            status="pending",
        )
        db.add(approval)
        db.commit()

    @staticmethod
    def supersede_approvals(db: Session, conversation_id: int) -> bool:
        """Retire open approvals once the conversation has moved on. The caller commits."""
        retired = db.execute(update(AgentApproval).where(
            AgentApproval.conversation_id == conversation_id,
            AgentApproval.status == "pending",
        ).values(status="superseded"))
        return retired.rowcount > 0

    @staticmethod
    def get_pending_approval(db: Session, conversation_id: int, user_id: int) -> Optional[AgentApproval]:
        return db.query(AgentApproval).filter(
            AgentApproval.conversation_id == conversation_id,
            AgentApproval.user_id == user_id,
            AgentApproval.status == "pending",
        ).order_by(AgentApproval.created_at.desc()).first()

    @staticmethod
    def get_approval_by_id(db: Session, action_id: str, user_id: Optional[int] = None) -> Optional[AgentApproval]:
        query = db.query(AgentApproval).filter(AgentApproval.id == action_id)
        if user_id is not None:
            query = query.filter(AgentApproval.user_id == user_id)
        return query.first()

    @staticmethod
    def claim_approval(
        db: Session,
        action_id: str,
        status: str,
        feedback: Optional[str] = None,
    ) -> bool:
        """Close a pending approval. Only one caller can succeed for a given id. The caller commits."""
        claimed = db.execute(update(AgentApproval).where(
            AgentApproval.id == action_id,
            AgentApproval.status == "pending",
        ).values(status=status, user_feedback=feedback))
        return claimed.rowcount == 1
