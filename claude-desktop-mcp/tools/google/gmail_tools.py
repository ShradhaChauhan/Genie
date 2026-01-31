import os
import base64
from typing import Literal, Optional, List
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from pydantic import BaseModel, Field
from .google_apis import create_service


class EmailMessage(BaseModel):
    msg_id: str = Field(..., description="The ID of the email message.")
    subject: str = Field(..., description="The subject of the email message.")
    sender: str = Field(..., description="The sender of the email message.")
    recipients: str = Field(..., description="The recipients of the email message.")
    body: str = Field(..., description="The body of the email message.")
    snippet: str = Field(..., description="A snippet of the email message.")
    has_attachments: bool = Field(..., description="Indicates if the email has attachments.")
    date: str = Field(..., description="The date when the email was sent.")
    star: bool = Field(..., description="Indicates if the email is starred.")
    label: str = Field(..., description="Labels associated with the email message.")


class EmailMessages(BaseModel):
    count: int = Field(..., description="The number of email messages.")
    messages: list[EmailMessage] = Field(..., description="List of email messages.")
    next_page_token: str | None = Field(..., description="Token for the next page of results.")


class GmailTool:
    API_NAME = 'gmail'
    API_VERSION = 'v1'
    SCOPES = ['https://mail.google.com/']

    def __init__(self, client_secret_file: str) -> None:
        self.client_secret_file = client_secret_file
        self._init_service()

    def _init_service(self) -> None:
        """Initialize the Gmail API service."""
        self.service = create_service(
            self.client_secret_file,
            self.API_NAME,
            self.API_VERSION,
            self.SCOPES
        )

    def send_email(
        self,
        to: str,
        subject: str,
        body: str,
        body_type: Literal['plain', 'html'] = 'plain',
        attachment_paths: Optional[List[str]] = None
    ) -> dict:
        """Send an email using the Gmail API."""
        try:
            message = MIMEMultipart()
            message['to'] = to
            message['subject'] = subject

            if body_type.lower() not in ['plain', 'html']:
                return {'error': 'Invalid body_type. Must be "plain" or "html".'}

            message.attach(MIMEText(body, body_type.lower()))

            if attachment_paths:
                for attachment_path in attachment_paths:
                    if os.path.exists(attachment_path):
                        filename = os.path.basename(attachment_path)
                        with open(attachment_path, "rb") as attachment:
                            part = MIMEBase("application", "octet-stream")
                            part.set_payload(attachment.read())

                        encoders.encode_base64(part)
                        part.add_header(
                            "Content-Disposition",
                            f"attachment; filename={filename}",
                        )
                        message.attach(part)
                    else:
                        return {'error': f'File not found: {attachment_path}'}

            raw_message = base64.urlsafe_b64encode(message.as_bytes()).decode('utf-8')
            response = self.service.users().messages().send(
                userId='me',
                body={'raw': raw_message}
            ).execute()

            return {'msg_id': response['id'], 'status': 'success'}

        except Exception as e:
            return {'error': str(e), 'status': 'failed'}

    def search_emails(
        self,
        query: Optional[str] = None,
        label: Literal['ALL', 'INBOX', 'SENT', 'DRAFT', 'SPAM', 'TRASH'] = 'INBOX',
        max_results: Optional[int] = 10,
        next_page_token: Optional[str] = None
    ) -> EmailMessages:
        """Search for emails in the user's mailbox."""
        messages = []
        next_page_token_ = next_page_token

        label_ = None if label == 'ALL' else [label]

        while True:
            result = self.service.users().messages().list(
                userId='me',
                q=query,
                labelIds=label_,
                maxResults=min(500, max_results - len(messages)) if max_results else 500,
                pageToken=next_page_token_,
            ).execute()

            messages.extend(result.get('messages', []))
            next_page_token_ = result.get('nextPageToken')

            if not next_page_token_ or (max_results and len(messages) >= max_results):
                break

        email_messages = []
        for message in messages:
            msg_id = message['id']
            msg_details = self.get_email_message_details(msg_id)
            email_messages.append(msg_details)

        email_messages_ = email_messages[:max_results] if max_results else email_messages

        return EmailMessages(
            count=len(email_messages_),
            messages=email_messages_,
            next_page_token=next_page_token_,
        )

    def get_email_message_details(self, msg_id: str) -> EmailMessage:
        """Retrieve metadata for a specific email."""
        message = self.service.users().messages().get(
            userId='me', id=msg_id, format='full'
        ).execute()

        payload = message['payload']
        headers = payload.get('headers', [])

        subject = next((h['value'] for h in headers if h['name'].lower() == 'subject'), 'No subject')
        sender = next((h['value'] for h in headers if h['name'] == 'From'), 'No sender')
        recipients = next((h['value'] for h in headers if h['name'] == 'To'), 'No recipients')
        snippet = message.get('snippet', 'No snippet')
        has_attachments = any(
            part.get('filename') for part in payload.get('parts', []) if part.get('filename')
        )
        date = next((h['value'] for h in headers if h['name'] == 'Date'), 'No date')
        star = 'STARRED' in message.get('labelIds', [])
        label = ', '.join(message.get('labelIds', []))

        return EmailMessage(
            msg_id=msg_id,
            subject=subject,
            sender=sender,
            recipients=recipients,
            body='<not included>',
            snippet=snippet,
            has_attachments=has_attachments,
            date=date,
            star=star,
            label=label
        )

    def get_email_message_body(self, msg_id: str) -> str:
        """Retrieve the full body of a specific email message."""
        message = self.service.users().messages().get(
            userId='me', id=msg_id, format='full'
        ).execute()
        payload = message['payload']
        return self._extract_body(payload)

    def _extract_body(self, payload: dict) -> str:
        """Extract plain-text email body."""
        body = '<Text body not available>'
        if 'parts' in payload:
            for part in payload['parts']:
                if part['mimeType'] == 'multipart/alternative':
                    for subpart in part['parts']:
                        if subpart['mimeType'] == 'text/plain' and 'data' in subpart['body']:
                            return base64.urlsafe_b64decode(subpart['body']['data']).decode('utf-8')
                elif part['mimeType'] == 'text/plain' and 'data' in part['body']:
                    return base64.urlsafe_b64decode(part['body']['data']).decode('utf-8')
        elif 'body' in payload and 'data' in payload['body']:
            body = base64.urlsafe_b64decode(payload['body']['data']).decode('utf-8')
        return body

    def delete_email_message(self, msg_id: str) -> dict:
        """Delete an email message."""
        try:
            self.service.users().messages().delete(userId='me', id=msg_id).execute()
            return {'status': 'success'}
        except Exception as e:
            return {'error': str(e), 'status': 'failed'}
