import os
from io import BytesIO
from PIL import Image, ImageOps
from django.core.files.base import ContentFile

# ডকুমেন্ট বা ভেক্টর ফাইলগুলো স্কিপ করবে; বাকি যেকোনো ইমেজ ফরম্যাট WebP হবে
SKIP_EXTS = (
    '.webp', '.pdf', '.doc', '.docx', '.xls', '.xlsx',
    '.csv', '.txt', '.zip', '.rar', '.svg', '.ai', '.eps', '.psd',
)


def convert_image_to_webp(image_field, quality=80, max_size=(2048, 2048)):
    """
    যেকোনো ফরম্যাটের নতুন আপলোড করা ছবিকে 80% কোয়ালিটিতে
    অটোমেটিক .webp ফরম্যাটে কনভার্ট করে।
    """
    if not image_field or not getattr(image_field, 'name', ''):
        return

    # আগেই সেভ করা ফাইল হলে (নতুন আপলোড না হলে) স্কিপ করবে
    if getattr(image_field, '_committed', True):
        return

    ext = os.path.splitext(image_field.name)[1].lower()
    if ext in SKIP_EXTS:
        return

    final_quality = 80
    min_dim = 2048
    if max_size and isinstance(max_size, (tuple, list)) and len(max_size) == 2:
        final_max_size = (max(max_size[0], min_dim), max(max_size[1], min_dim))
    else:
        final_max_size = (min_dim, min_dim)

    try:
        image_field.seek(0)
        img = Image.open(image_field)
        img = ImageOps.exif_transpose(img)

        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGBA')
        else:
            img = img.convert('RGB')

        if img.width > final_max_size[0] or img.height > final_max_size[1]:
            img.thumbnail(final_max_size, Image.Resampling.LANCZOS)

        buffer = BytesIO()
        img.save(
            buffer,
            format='WEBP',
            quality=final_quality,
            method=6,
            exact=True,
        )
        buffer.seek(0)

        base_name = os.path.splitext(os.path.basename(image_field.name))[0]
        new_name = f"{base_name}.webp"
        image_field.save(new_name, ContentFile(buffer.read()), save=False)
    except Exception:
        pass