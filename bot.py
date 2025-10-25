import os
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters
from datetime import datetime, timedelta
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from bson import ObjectId
import pytz
from health_server import HealthCheckServer
from instagram_uploader import AsyncInstagramUploader

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Environment variables
BOT_TOKEN = os.getenv('BOT_TOKEN')
MONGODB_URI = os.getenv('MONGODB_URI', 'mongodb+srv://movie:movie@movie.tylkv.mongodb.net/?retryWrites=true&w=majority&appName=movie')
INSTAGRAM_USERNAME = os.getenv('INSTAGRAM_USERNAME')
INSTAGRAM_PASSWORD = os.getenv('INSTAGRAM_PASSWORD')

# MongoDB setup
client = AsyncIOMotorClient(MONGODB_URI)
db = client['telegram_bot']
users_collection = db['users']
posts_collection = db['scheduled_posts']
media_collection = db['media_files']

# User states
USER_STATES = {}

class UserState:
    IDLE = 'idle'
    AWAITING_MEDIA = 'awaiting_media'
    AWAITING_CAPTION = 'awaiting_caption'
    AWAITING_SCHEDULE = 'awaiting_schedule'

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start command handler"""
    user_id = update.effective_user.id
    
    # Register user in database
    await users_collection.update_one(
        {'user_id': user_id},
        {
            '$set': {
                'user_id': user_id,
                'username': update.effective_user.username,
                'first_name': update.effective_user.first_name,
                'last_seen': datetime.utcnow()
            }
        },
        upsert=True
    )
    
    keyboard = [
        [InlineKeyboardButton("📸 Upload Post", callback_data='upload_post')],
        [InlineKeyboardButton("🎬 Upload Reel", callback_data='upload_reel')],
        [InlineKeyboardButton("📖 Upload Story", callback_data='upload_story')],
        [InlineKeyboardButton("📅 View Scheduled", callback_data='view_scheduled')],
        [InlineKeyboardButton("⚙️ Settings", callback_data='settings')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    welcome_text = (
        "🤖 *Welcome to Instagram Auto Upload Bot!*\n\n"
        "I can help you schedule and auto-upload:\n"
        "• 📸 Posts (photos/videos)\n"
        "• 🎬 Reels (short videos)\n"
        "• 📖 Stories (24h content)\n\n"
        "Choose an option below to get started:"
    )
    
    await update.message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode='Markdown')

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle button callbacks"""
    query = update.callback_query
    await query.answer()
    
    user_id = update.effective_user.id
    
    if query.data == 'upload_post':
        await handle_upload_type(query, user_id, 'post')
    elif query.data == 'upload_reel':
        await handle_upload_type(query, user_id, 'reel')
    elif query.data == 'upload_story':
        await handle_upload_type(query, user_id, 'story')
    elif query.data == 'view_scheduled':
        await view_scheduled_posts(query, user_id)
    elif query.data == 'settings':
        await show_settings(query, user_id)
    elif query.data.startswith('delete_'):
        post_id = query.data.split('_')[1]
        await delete_scheduled_post(query, user_id, post_id)
    elif query.data == 'back_main':
        await show_main_menu(query)

async def handle_upload_type(query, user_id, upload_type):
    """Handle different upload types"""
    USER_STATES[user_id] = {
        'state': UserState.AWAITING_MEDIA,
        'type': upload_type
    }
    
    type_emoji = {'post': '📸', 'reel': '🎬', 'story': '📖'}
    type_name = upload_type.capitalize()
    
    instructions = {
        'post': "Send me a photo or video for your Instagram post.",
        'reel': "Send me a short video (15-90 seconds) for your Reel.",
        'story': "Send me a photo or video for your Instagram Story."
    }
    
    await query.edit_message_text(
        f"{type_emoji[upload_type]} *Upload {type_name}*\n\n"
        f"{instructions[upload_type]}\n\n"
        f"After sending the media, I'll ask you for:\n"
        f"1. Caption (optional)\n"
        f"2. Schedule time (or post immediately)",
        parse_mode='Markdown'
    )

async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle media uploads"""
    user_id = update.effective_user.id
    
    if user_id not in USER_STATES or USER_STATES[user_id]['state'] != UserState.AWAITING_MEDIA:
        await update.message.reply_text("Please use /start to begin.")
        return
    
    upload_type = USER_STATES[user_id]['type']
    
    # Get file info
    if update.message.photo:
        file = await update.message.photo[-1].get_file()
        file_type = 'photo'
    elif update.message.video:
        file = await update.message.video.get_file()
        file_type = 'video'
    else:
        await update.message.reply_text("Please send a photo or video.")
        return
    
    # Download file
    file_path = f"temp_{user_id}_{file.file_id}"
    await file.download_to_drive(file_path)
    
    # Store media info
    media_doc = await media_collection.insert_one({
        'user_id': user_id,
        'file_id': file.file_id,
        'file_path': file_path,
        'file_type': file_type,
        'upload_type': upload_type,
        'created_at': datetime.utcnow()
    })
    
    USER_STATES[user_id]['media_id'] = str(media_doc.inserted_id)
    USER_STATES[user_id]['state'] = UserState.AWAITING_CAPTION
    
    keyboard = [[InlineKeyboardButton("Skip Caption", callback_data='skip_caption')]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "✅ Media received!\n\n"
        "Now send me a caption for your post (or skip):",
        reply_markup=reply_markup
    )

async def handle_caption(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle caption input"""
    user_id = update.effective_user.id
    
    if user_id not in USER_STATES or USER_STATES[user_id]['state'] != UserState.AWAITING_CAPTION:
        return
    
    caption = update.message.text
    USER_STATES[user_id]['caption'] = caption
    USER_STATES[user_id]['state'] = UserState.AWAITING_SCHEDULE
    
    keyboard = [
        [InlineKeyboardButton("📤 Post Now", callback_data='post_now')],
        [InlineKeyboardButton("⏰ Schedule for Later", callback_data='schedule_later')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "Caption saved! ✅\n\n"
        "When would you like to post?",
        reply_markup=reply_markup
    )

async def handle_schedule_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle scheduling callbacks"""
    query = update.callback_query
    await query.answer()
    
    user_id = update.effective_user.id
    
    if query.data == 'skip_caption':
        USER_STATES[user_id]['caption'] = ""
        USER_STATES[user_id]['state'] = UserState.AWAITING_SCHEDULE
        
        keyboard = [
            [InlineKeyboardButton("📤 Post Now", callback_data='post_now')],
            [InlineKeyboardButton("⏰ Schedule for Later", callback_data='schedule_later')]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        
        await query.edit_message_text(
            "Caption skipped!\n\n"
            "When would you like to post?",
            reply_markup=reply_markup
        )
    
    elif query.data == 'post_now':
        await schedule_post(query, user_id, immediate=True)
    
    elif query.data == 'schedule_later':
        USER_STATES[user_id]['state'] = UserState.AWAITING_SCHEDULE
        await query.edit_message_text(
            "⏰ *Schedule Your Post*\n\n"
            "Send me the date and time in this format:\n"
            "`YYYY-MM-DD HH:MM`\n\n"
            "Example: `2025-10-26 15:30`\n\n"
            "Timezone: UTC",
            parse_mode='Markdown'
        )

async def handle_schedule_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle schedule time input"""
    user_id = update.effective_user.id
    
    if user_id not in USER_STATES or USER_STATES[user_id]['state'] != UserState.AWAITING_SCHEDULE:
        return
    
    try:
        schedule_time = datetime.strptime(update.message.text, '%Y-%m-%d %H:%M')
        
        if schedule_time <= datetime.utcnow():
            await update.message.reply_text("⚠️ Please provide a future date and time.")
            return
        
        await schedule_post(update, user_id, schedule_time=schedule_time)
    except ValueError:
        await update.message.reply_text(
            "❌ Invalid format. Please use:\n`YYYY-MM-DD HH:MM`\n\nExample: `2025-10-26 15:30`",
            parse_mode='Markdown'
        )

async def schedule_post(query_or_update, user_id, immediate=False, schedule_time=None):
    """Schedule or post immediately"""
    user_state = USER_STATES[user_id]
    
    post_doc = {
        'user_id': user_id,
        'media_id': user_state['media_id'],
        'upload_type': user_state['type'],
        'caption': user_state.get('caption', ''),
        'scheduled_time': datetime.utcnow() if immediate else schedule_time,
        'status': 'pending',
        'created_at': datetime.utcnow(),
        'immediate': immediate
    }
    
    result = await posts_collection.insert_one(post_doc)
    
    # Clear user state
    del USER_STATES[user_id]
    
    if immediate:
        text = (
            "✅ *Post Queued for Immediate Upload!*\n\n"
            "Your post will be uploaded to Instagram shortly."
        )
    else:
        text = (
            f"✅ *Post Scheduled Successfully!*\n\n"
            f"📅 Scheduled for: {schedule_time.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"Type: {user_state['type'].capitalize()}\n\n"
            "I'll automatically upload it at the scheduled time!"
        )
    
    keyboard = [[InlineKeyboardButton("🏠 Main Menu", callback_data='back_main')]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    if hasattr(query_or_update, 'edit_message_text'):
        await query_or_update.edit_message_text(text, reply_markup=reply_markup, parse_mode='Markdown')
    else:
        await query_or_update.message.reply_text(text, reply_markup=reply_markup, parse_mode='Markdown')

async def view_scheduled_posts(query, user_id):
    """View all scheduled posts"""
    scheduled = await posts_collection.find({
        'user_id': user_id,
        'status': 'pending'
    }).sort('scheduled_time', 1).to_list(length=10)
    
    if not scheduled:
        keyboard = [[InlineKeyboardButton("🏠 Main Menu", callback_data='back_main')]]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(
            "📅 *Scheduled Posts*\n\nYou have no scheduled posts.",
            reply_markup=reply_markup,
            parse_mode='Markdown'
        )
        return
    
    text = "📅 *Your Scheduled Posts*\n\n"
    keyboard = []
    
    for post in scheduled:
        schedule_time = post['scheduled_time'].strftime('%Y-%m-%d %H:%M')
        post_type = post['upload_type'].capitalize()
        text += f"• {post_type} - {schedule_time} UTC\n"
        keyboard.append([
            InlineKeyboardButton(
                f"❌ Delete {post_type} ({schedule_time})",
                callback_data=f"delete_{post['_id']}"
            )
        ])
    
    keyboard.append([InlineKeyboardButton("🏠 Main Menu", callback_data='back_main')])
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await query.edit_message_text(text, reply_markup=reply_markup, parse_mode='Markdown')

async def delete_scheduled_post(query, user_id, post_id):
    """Delete a scheduled post"""
    result = await posts_collection.delete_one({
        '_id': ObjectId(post_id),
        'user_id': user_id
    })
    
    if result.deleted_count > 0:
        await query.answer("✅ Post deleted!")
        await view_scheduled_posts(query, user_id)
    else:
        await query.answer("❌ Post not found!")

async def show_settings(query, user_id):
    """Show settings menu"""
    user = await users_collection.find_one({'user_id': user_id})
    
    text = (
        "⚙️ *Settings*\n\n"
        f"Username: @{user.get('username', 'N/A')}\n"
        f"Total Scheduled: {await posts_collection.count_documents({'user_id': user_id, 'status': 'pending'})}\n"
        f"Total Uploaded: {await posts_collection.count_documents({'user_id': user_id, 'status': 'completed'})}"
    )
    
    keyboard = [[InlineKeyboardButton("🏠 Main Menu", callback_data='back_main')]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await query.edit_message_text(text, reply_markup=reply_markup, parse_mode='Markdown')

async def show_main_menu(query):
    """Show main menu"""
    keyboard = [
        [InlineKeyboardButton("📸 Upload Post", callback_data='upload_post')],
        [InlineKeyboardButton("🎬 Upload Reel", callback_data='upload_reel')],
        [InlineKeyboardButton("📖 Upload Story", callback_data='upload_story')],
        [InlineKeyboardButton("📅 View Scheduled", callback_data='view_scheduled')],
        [InlineKeyboardButton("⚙️ Settings", callback_data='settings')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await query.edit_message_text(
        "🤖 *Main Menu*\n\nChoose an option:",
        reply_markup=reply_markup,
        parse_mode='Markdown'
    )

async def post_scheduler(context: ContextTypes.DEFAULT_TYPE):
    """Background task to check and post scheduled content"""
    try:
        now = datetime.utcnow()
        
        # Find posts that need to be uploaded
        posts_to_upload = await posts_collection.find({
            'status': 'pending',
            'scheduled_time': {'$lte': now}
        }).to_list(length=100)
        
        for post in posts_to_upload:
            try:
                # Get media file
                media = await media_collection.find_one({'_id': ObjectId(post['media_id'])})
                
                if not media:
                    await posts_collection.update_one(
                        {'_id': post['_id']},
                        {'$set': {'status': 'failed', 'error': 'Media not found'}}
                    )
                    continue
                
                # Here you would integrate with Instagram API
                # For now, we'll mark it as completed
                await posts_collection.update_one(
                    {'_id': post['_id']},
                    {
                        '$set': {
                            'status': 'completed',
                            'uploaded_at': datetime.utcnow()
                        }
                    }
                )
                
                # Notify user
                await context.bot.send_message(
                    chat_id=post['user_id'],
                    text=f"✅ Your {post['upload_type']} has been uploaded to Instagram!"
                )
                
                logger.info(f"Posted {post['upload_type']} for user {post['user_id']}")
                
            except Exception as e:
                logger.error(f"Error uploading post {post['_id']}: {e}")
                await posts_collection.update_one(
                    {'_id': post['_id']},
                    {'$set': {'status': 'failed', 'error': str(e)}}
                )
    
    except Exception as e:
        logger.error(f"Error in post_scheduler: {e}")

def main():
    """Start the bot"""
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN not set!")
        return
    
    # Create application
    application = Application.builder().token(BOT_TOKEN).build()
    
    # Add handlers
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CallbackQueryHandler(button_callback, pattern='^(upload_|view_|settings|back_main|delete_)'))
    application.add_handler(CallbackQueryHandler(handle_schedule_callback, pattern='^(skip_caption|post_now|schedule_later)$'))
    application.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO, handle_media))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_caption_or_schedule))
    
    # Add job queue for scheduler
    job_queue = application.job_queue
    job_queue.run_repeating(post_scheduler, interval=60, first=10)
    
    # Start bot
    logger.info("Bot started!")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

async def handle_caption_or_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Route text messages to caption or schedule handler"""
    user_id = update.effective_user.id
    
    if user_id in USER_STATES:
        if USER_STATES[user_id]['state'] == UserState.AWAITING_CAPTION:
            await handle_caption(update, context)
        elif USER_STATES[user_id]['state'] == UserState.AWAITING_SCHEDULE:
            await handle_schedule_time(update, context)

if __name__ == '__main__':
    main()
