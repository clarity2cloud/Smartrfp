from app.core.database import supabase


class StorageService:
    """File storage via Appwrite Storage (routed through the supabase compatibility layer)."""

    def __init__(self):
        self.client = supabase.storage

    async def upload_file(self, bucket: str, path: str, file_content: bytes, content_type: str) -> str:
        """
        Uploads a file to Appwrite Storage and returns the public URL.
        """
        self.client.from_(bucket).upload(path, file_content, {"content-type": content_type})
        return self.client.from_(bucket).get_public_url(path)

    def get_file_url(self, bucket: str, path: str) -> str:
        """
        Returns the public URL for a file.
        """
        return self.client.from_(bucket).get_public_url(path)


storage_service = StorageService()
