import asyncio
import logging
import os
import signal
import tempfile
from typing import Any, Dict, List

import redis.exceptions

from app.core.database import supabase
from app.services import webhook_service
from app.services.job_queue import job_queue

logger = logging.getLogger(__name__)


def _file_payload_from_storage(files: List[Dict[str, Any]]) -> tuple[List[dict], str]:
    temp_dir = tempfile.mkdtemp(prefix="smartrfp-worker-")
    hydrated: List[dict] = []
    for file_info in files:
        storage_path = file_info["storage_path"]
        filename = file_info["filename"]
        content = supabase.storage.from_("documents").download(storage_path)
        dest = os.path.join(temp_dir, os.path.basename(filename))
        with open(dest, "wb") as fh:
            fh.write(content)
        hydrated.append(
            {
                "content": dest,
                "filename": filename,
                "file_type": file_info.get("file_type") or "application/octet-stream",
                "size_bytes": file_info.get("size_bytes") or len(content or b""),
            }
        )
    return hydrated, temp_dir


async def _run_rfp_parse(payload: Dict[str, Any]) -> None:
    from app.api.v1.rfps import process_rfp_background

    files, temp_dir = await asyncio.to_thread(_file_payload_from_storage, payload["files"])
    await process_rfp_background(
        rfp_id=payload["rfp_id"],
        files=files,
        organization_id=payload["organization_id"],
        title=payload["title"],
        user_id=payload["user_id"],
        temp_dir=temp_dir,
        auth_token=payload.get("auth_token"),
    )


async def _run_rfp_additional_parse(payload: Dict[str, Any]) -> None:
    from app.api.v1.rfps import _process_additional_rfp_documents

    files, temp_dir = await asyncio.to_thread(_file_payload_from_storage, payload["files"])
    await _process_additional_rfp_documents(
        rfp_id=payload["rfp_id"],
        files=files,
        organization_id=payload["organization_id"],
        title=payload["title"],
        user_id=payload["user_id"],
        previous_status=payload.get("previous_status") or "parsed",
        temp_dir=temp_dir,
    )


async def _run_answer_batch(payload: Dict[str, Any]) -> None:
    from app.services.answer_generator import answer_generator_service

    questions_res = await asyncio.to_thread(
        lambda: supabase.table("questions").select("*").in_("id", payload["question_ids"]).execute()
    )
    questions = questions_res.data or []
    if not questions:
        logger.warning("Answer batch job has no questions job_id=%s", payload.get("job_id"))
        return

    result = await answer_generator_service.generate_answers_batch(
        questions=questions,
        organization_id=payload["organization_id"],
        tone=payload.get("tone") or "standard",
        auth_token=payload.get("auth_token"),
    )

    # Notify subscribed webhooks that the batch finished.
    rfp_ids = sorted({str(q.get("rfp_id")) for q in questions if q.get("rfp_id")})
    await webhook_service.deliver(
        payload["organization_id"],
        webhook_service.EVENT_BATCH_COMPLETED,
        {
            "job_id": payload.get("job_id"),
            "total_questions": len(questions),
            "successful_answers": result.get("successful", len(result.get("results", []))),
            "rfp_ids": rfp_ids,
            "tone": payload.get("tone") or "standard",
        },
    )

    if result.get("successful"):
        pass


async def handle_job(message: Dict[str, Any]) -> None:
    job_type = message.get("type")
    payload = message.get("payload") or {}
    payload["job_id"] = message.get("job_id")

    if job_type == "rfp_parse":
        await _run_rfp_parse(payload)
    elif job_type == "rfp_additional_parse":
        await _run_rfp_additional_parse(payload)
    elif job_type == "answer_batch":
        await _run_answer_batch(payload)
    else:
        logger.warning("Unknown worker job type=%s job_id=%s", job_type, message.get("job_id"))


_shutdown_requested = False


def _request_shutdown(*_: object) -> None:
    global _shutdown_requested
    _shutdown_requested = True
    logger.info("Shutdown signal received — will stop after current job completes")


async def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    logger.info("SmartRFP worker started")

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_shutdown)
        except NotImplementedError:
            signal.signal(sig, _request_shutdown)

    while not _shutdown_requested:
        try:
            message = await job_queue.pop(timeout=5)

            if not message:
                continue

        except redis.exceptions.TimeoutError:
            logger.warning("Redis timeout, retrying in 2 seconds...")
            await asyncio.sleep(2)
            continue

        except Exception as exc:
            logger.exception("Worker loop error: %s", exc)
            await asyncio.sleep(5)
            continue

        job_id = message.get("job_id")
        try:
            logger.info("Worker processing job_id=%s type=%s", job_id, message.get("type"))
            await handle_job(message)
            logger.info("Worker completed job_id=%s", job_id)
        except Exception as exc:
            attempts = int(message.get("attempts") or 0) + 1
            message["attempts"] = attempts
            logger.exception("Worker job failed job_id=%s attempt=%d error=%s", job_id, attempts, exc)
            if attempts < 3:
                await job_queue.requeue(message, delay_seconds=min(60, 5 * attempts))
            else:
                logger.error("Worker job dead-lettered job_id=%s type=%s", job_id, message.get("type"))

    logger.info("Worker exiting cleanly after graceful shutdown")


if __name__ == "__main__":
    asyncio.run(main())
