.PHONY: dev test migrate lint stop

dev:
	docker compose up --build

stop:
	docker compose down

test:
	docker compose exec backend pytest
	cd frontend && npm test

migrate:
	docker compose exec backend alembic upgrade head

lint:
	docker compose exec backend ruff check app
	cd frontend && npm run lint
