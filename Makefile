.PHONY: setup run-baseline run-integrated serve test logs down clean help

help:
	@echo "DevBench — VOYGR Phase 2 geospatial LLM benchmark"
	@echo ""
	@echo "  make setup           Start services (PostGIS, DynamoDB Local, Redis) + load OSM data"
	@echo "  make run-baseline    Run Categories A + B  (no VOYGR_API_KEY required)"
	@echo "  make run-integrated  Run all categories    (Category C needs VOYGR_API_KEY)"
	@echo "  make serve           Start the FastAPI results dashboard on :8080"
	@echo "  make test            Run the test suite"
	@echo "  make logs            Tail docker-compose logs"
	@echo "  make down            Stop services (keep volumes)"
	@echo "  make clean           Stop services, drop volumes, remove OSM fixtures"

# First run: bring up the stack and seed PostGIS with the OSM extract.
setup:
	docker compose up -d --build
	python -m spatial.setup

run-baseline:
	PYTHONPATH=. python scripts/run_baseline.py

run-integrated:
	PYTHONPATH=. python scripts/run_integrated.py

serve:
	uvicorn api.main:app --host 0.0.0.0 --port 8080 --reload

test:
	pytest tests/

logs:
	docker compose logs -f

down:
	docker compose down

clean:
	docker compose down -v
	rm -f spatial/fixtures/*.pbf
