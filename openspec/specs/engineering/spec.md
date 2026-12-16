# Engineering Studio Specification

## Purpose

Keep coding preferences scoped to a single conversation and make the source context visible to its owner.

## Requirements

### Requirement: Conversation isolation
The application SHALL clear temporary source files when the active conversation changes.

#### Scenario: Move to a new conversation
- **WHEN** a person starts a new conversation after providing files
- **THEN** the next request contains no excerpts from those files

### Requirement: Owner controls transmission
The application SHALL send engineering instructions only in opted-in text conversations.

#### Scenario: Review a response
- **WHEN** a person checks a JSON snippet
- **THEN** the application reports syntax errors without executing any generated code
