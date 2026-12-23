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


def delete_checkpoints(db: Session, thread_id: int | str) -> None:
    """Delete a conversation's saved agent state. The caller commits."""
    for model in (AgentCheckpointWrite, AgentCheckpointBlob, AgentCheckpoint):
        db.execute(delete(model).where(model.thread_id == str(thread_id)))


class ChatCRUD:
    @staticmethod
    def create_conversation(db: Session, user_id: int, title: str) -> Conversation:
        db_conv = Conversation(user_id=user_id, title=title)
        db.add(db_conv)
        db.flush()
        # Older databases can hold state left behind under a reused id.
        delete_checkpoints(db, db_conv.id)
        db.commit()
        db.refresh(db_conv)
        return db_conv

    @staticmethod
    def get_conversation(db: Session, conversation_id: int) -> Optional[Conversation]:
        return db.query(Conversation).filter(Conversation.id == conversation_id).first()

    @staticmethod
    def get_conversations_for_user(db: Session, user_id: int) -> List[Conversation]:
        return db.query(Conversation).filter(
            Conversation.user_id == user_id
        ).order_by(Conversation.created_at.desc(), Conversation.id.desc()).all()

    @staticmethod
    def add_message(db: Session, conversation_id: int, role: str, content: str) -> Message:
        db_msg = Message(conversation_id=conversation_id, role=role, content=content)
        db.add(db_msg)
        db.commit()
        db.refresh(db_msg)
        return db_msg

    @staticmethod
    def get_messages_for_conversation(db: Session, conversation_id: int) -> List[Message]:
        return db.query(Message).filter(
            Message.conversation_id == conversation_id
        ).order_by(Message.created_at.asc(), Message.id.asc()).all()

    @staticmethod
    def delete_conversation(db: Session, conversation_id: int, user_id: int) -> bool:
        # The lock stops a running reply from adding an approval half way through.
        conv = db.query(Conversation).filter(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id
        ).with_for_update().first()
        if not conv:
            return False
        delete_checkpoints(db, conversation_id)
        db.execute(delete(AgentApproval).where(AgentApproval.conversation_id == conversation_id))
        # Memories belong to the user and outlive the conversation they came from.
        db.execute(update(UserMemory).where(UserMemory.source_conversation_id == conversation_id)
                   .values(source_conversation_id=None))
        db.delete(conv)
        db.commit()
        return True

    @staticmethod
    def purge_if_deleted(db: Session, conversation_id: int) -> None:
        """Remove state written by a reply that outlived its conversation."""
        if db.get(Conversation, conversation_id) is None:
            delete_checkpoints(db, conversation_id)
            db.commit()

    @staticmethod
    def create_approval(
        db: Session,
        action_id: str,
        conversation_id: int,
        user_id: int,
        tool_name: str,
        tier: int,
        parameters: Any,
        rationale: str,
        diff: Optional[str] = None,
        model_used: Optional[str] = None,
    ) -> AgentApproval:
        """Record the one open approval of a conversation. A used id is never reopened."""
        conversation = db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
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
        db.refresh(approval)
        return approval

    @staticmethod
    def supersede_approvals(db: Session, conversation_id: int) -> None:
        """Retire open approvals once the conversation has moved on. The caller commits."""
        db.execute(update(AgentApproval).where(
            AgentApproval.conversation_id == conversation_id,
            AgentApproval.status == "pending",
        ).values(status="superseded"))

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
