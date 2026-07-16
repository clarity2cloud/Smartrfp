import logging
from io import BytesIO
from typing import Any, Dict

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.core.database import supabase
from app.services.export_service import export_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/export", tags=["Export"])


@router.get("/rfps/{rfp_id}/docx")
async def export_rfp_as_docx(
    rfp_id: str,
):
    """Export RFP response as DOCX file."""
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=403, detail="Access denied")

        result = await export_service.export_rfp_response(
            rfp_id=str(rfp_id),
            format="docx",
            organization_id="default",
        )

        if not result["success"]:
            raise HTTPException(status_code=400, detail=result["error"])

        return StreamingResponse(
            BytesIO(result["file_data"]),
            media_type=result["content_type"],
            headers={"Content-Disposition": f"attachment; filename={result['filename']}"},
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Export error: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during export")


@router.get("/rfps/{rfp_id}/pdf")
async def export_rfp_as_pdf(
    rfp_id: str,
):
    """Export RFP response as PDF file."""
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=403, detail="Access denied")

        result = await export_service.export_rfp_response(
            rfp_id=str(rfp_id),
            format="pdf",
            organization_id="default",
        )

        if not result["success"]:
            raise HTTPException(status_code=400, detail=result["error"])

        return StreamingResponse(
            BytesIO(result["file_data"]),
            media_type=result["content_type"],
            headers={"Content-Disposition": f'attachment; filename="{result["filename"]}"'},
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Export error: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during export")


@router.get("/rfps/{rfp_id}/csv")
async def export_rfp_as_csv(
    rfp_id: str,
):
    """Export RFP response as CSV file."""
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=403, detail="Access denied")

        result = await export_service.export_rfp_response(
            rfp_id=str(rfp_id),
            format="csv",
            organization_id="default",
        )

        if not result["success"]:
            raise HTTPException(status_code=400, detail=result["error"])

        return StreamingResponse(
            BytesIO(result["file_data"]),
            media_type=result["content_type"],
            headers={
                "Content-Disposition": f'attachment; filename="{result["filename"]}"',
                "Cache-Control": "no-cache",
            },
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Export error: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during export")


@router.get("/rfps/{rfp_id}/xlsx")
async def export_rfp_as_xlsx(
    rfp_id: str,
):
    """Export RFP response as Excel (XLSX) file."""
    try:
        rfp = supabase.table("rfps").select("organization_id").eq("id", str(rfp_id)).execute()
        if not rfp.data:
            raise HTTPException(status_code=403, detail="Access denied")

        result = await export_service.export_rfp_response(
            rfp_id=str(rfp_id),
            format="xlsx",
            organization_id="default",
        )

        if not result["success"]:
            raise HTTPException(status_code=400, detail=result["error"])

        return StreamingResponse(
            BytesIO(result["file_data"]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{result["filename"]}"',
                "Cache-Control": "no-cache",
            },
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Export error: {e}")
        raise HTTPException(status_code=500, detail="An error occurred during export")

