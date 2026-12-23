# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

The desktop app will show the same web interface in its own window, so web design rules keep applying.

## Purpose

A personal assistant that people install on their own Mac or Windows PC. The app checks the computer, recommends a suitable model and sets itself up. Later it works with the user's files, with permission.

**Promise: install, open, press one button, chat.** This comes before features. It is the goal, not today's state: there is no installer yet. [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) lists what works.

## Users

People who are not developers and want a private assistant on an ordinary computer. They should not need to understand models, keys or settings.

## What Sets It Apart

- No list of models to understand and no settings to get right.
- Private by default: nothing goes to a cloud service unless the user chooses it.
- One permission system for everything the assistant does on the computer.

Whether people value this is not tested yet.

## Constraints

- At most one required choice before the first message.
- Local use needs no account, key, terminal or second program.
- Everyday words only outside advanced settings.
- The app tries to repair a problem before it shows an error. Every problem screen has one main button.
- Every choice can be undone.

## Capabilities Today

The web version offers:

- Conversations with replies that appear as they are written, saved history and deletion
- Four chat modes, and Agent Studio with file and command tools that are off by default
- Custom instructions and remembered facts
- Light, dark and system themes
- Accounts with plans and daily quotas. Paid plans cannot be bought.

It uses models from Groq in the cloud. Local models are planned.

## Stack

- Frontend: React 19, TypeScript, Vite, Tailwind CSS v4, React Router 7
- Backend: FastAPI, LangGraph, SQLAlchemy, Pydantic v2
- Data: SQLite or PostgreSQL. Sign-in on the website uses Supabase.
- Planned for the desktop: Tauri 2, llama.cpp
