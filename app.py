from flask import Flask, render_template, jsonify, request, Response, stream_with_context
from flask_cors import CORS
import yt_dlp
import requests
import time
import json
import re
import random
from urllib.parse import urlencode

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

# Cache for audio URLs (expires after 30 minutes for better freshness)
audio_cache = {}
CACHE_EXPIRY = 1800  # 30 minutes

# ✅ ADDED: Maximum allowed song duration in seconds (15 minutes = 900 seconds)
MAX_SONG_DURATION = 900  # 15 minutes in seconds

def is_duration_allowed(duration):
    """Check if song duration is within allowed limit"""
    if not duration or duration <= 0:
        return True  # Allow unknown durations
    return duration <= MAX_SONG_DURATION

def filter_long_songs(entries):
    """Filter out songs longer than MAX_SONG_DURATION"""
    if not entries:
        return []
    
    filtered = []
    for entry in entries:
        if entry and entry.get('id'):
            duration = entry.get('duration', 0)
            if is_duration_allowed(duration):
                filtered.append(entry)
            else:
                print(f"[FILTER] Skipped long song: {entry.get('title', 'Unknown')} ({duration}s)")
    
    return filtered

def get_ydl_opts():
    """Enhanced yt-dlp options with better format selection"""
    return {
        'format': 'bestaudio/best',
        'quiet': True,
        'no_warnings': True,
        'extract_flat': False,
        'nocheckcertificate': True,
        'socket_timeout': 30,
        'retries': 10,
        'fragment_retries': 10,
        'ignoreerrors': True,
        'geo_bypass': True,
        'prefer_free_formats': True,
        # ADDED: Filter by duration during extraction
        'match_filter': f"duration <= {MAX_SONG_DURATION}",
        # Enhanced extraction
        'extractor_args': {
            'youtube': {
                'player_client': ['android', 'web'],
                'skip': ['hls', 'dash']
            }
        }
    }

def get_search_opts():
    return {
        'quiet': True,
        'extract_flat': True,
        'skip_download': True,
        'ignoreerrors': True,
        'geo_bypass': True,
        # ADDED: Filter by duration in search
        'match_filter': f"duration <= {MAX_SONG_DURATION}",
    }

def get_thumbnail_url(entry):
    """Extract the best thumbnail URL from a YouTube entry"""
    try:
        # Try to get thumbnails list
        if entry.get('thumbnails'):
            thumbnails = entry.get('thumbnails', [])
            if thumbnails:
                # Sort by width (largest first)
                thumbnails.sort(key=lambda x: x.get('width', 0), reverse=True)
                # Get the first valid thumbnail
                for thumb in thumbnails:
                    url = thumb.get('url', '')
                    if url and url.startswith('http'):
                        return url
        
        # Try thumbnail field
        thumbnail = entry.get('thumbnail', '')
        if thumbnail and thumbnail.startswith('http'):
            return thumbnail
        
        # Generate YouTube thumbnail URL from video ID
        video_id = entry.get('id')
        if video_id:
            # Try different thumbnail qualities
            return f'https://img.youtube.com/vi/{video_id}/hqdefault.jpg'
                
    except Exception as e:
        print(f"[THUMBNAIL ERROR] {str(e)}")
    
    return ''

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/search')
def search():
    query = request.args.get('q', '').strip()
    limit = int(request.args.get('limit', 20))
    
    if not query:
        return jsonify({'error': 'Search query required'}), 400
    
    print(f"[SEARCH] Query: {query}")
    
    try:
        with yt_dlp.YoutubeDL(get_search_opts()) as ydl:
            search_query = f"ytsearch{limit}:{query}"
            result = ydl.extract_info(search_query, download=False)
            
            if not result or 'entries' not in result:
                return jsonify({'error': 'No results found'}), 404
            
            # ✅ ADDED: Filter out long songs
            entries = filter_long_songs(result.get('entries', []))
            
            results = []
            for entry in entries:
                if entry and entry.get('id'):
                    thumbnail = get_thumbnail_url(entry)
                    
                    # Clean up title
                    title = entry.get('title', 'Unknown Title')
                    title = re.sub(r'\s*\(Official.*?\)', '', title, flags=re.IGNORECASE)
                    title = re.sub(r'\s*\[.*?\]', '', title)
                    title = re.sub(r'\s*ft\.?.*', '', title, flags=re.IGNORECASE)
                    title = title.strip()
                    
                    results.append({
                        'id': entry.get('id', ''),
                        'title': title[:100],
                        'duration': entry.get('duration', 0),
                        'uploader': entry.get('uploader', entry.get('channel', 'Unknown Artist'))[:50],
                        'thumbnail': thumbnail,
                        'channel': entry.get('channel', 'Unknown')[:50]
                    })
            
            print(f"[SEARCH] Found {len(results)} results for '{query}' (after filtering)")
            return jsonify({'results': results})
            
    except Exception as e:
        print(f"[SEARCH ERROR] {str(e)}")
        return jsonify({'error': 'Search service unavailable', 'details': str(e)}), 500

@app.route('/play/<video_id>')
def play(video_id):
    print(f"[PLAY] Requesting: {video_id}")
    
    try:
        # Check cache first
        if video_id in audio_cache:
            cache_data = audio_cache[video_id]
            if time.time() - cache_data['timestamp'] < CACHE_EXPIRY:
                # ✅ ADDED: Check duration even in cached songs
                duration = cache_data.get('duration', 0)
                if not is_duration_allowed(duration):
                    print(f"[PLAY REJECTED] Song too long: {duration}s")
                    return jsonify({'error': 'Song exceeds maximum allowed duration (15 minutes)'}), 403
                
                print(f"[PLAY] Using cached URL for {video_id}")
                return jsonify({
                    'url': f'/stream/{video_id}',
                    'title': cache_data.get('title', 'Unknown'),
                    'thumbnail': cache_data.get('thumbnail', ''),
                    'duration': cache_data.get('duration', 0),
                    'direct_url': cache_data.get('direct_url', ''),
                    'uploader': cache_data.get('uploader', 'Unknown')
                })
            else:
                # Remove expired cache
                del audio_cache[video_id]
        
        # Get fresh data with enhanced options
        ydl_opts = get_ydl_opts()
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            url = f"https://www.youtube.com/watch?v={video_id}"
            info = ydl.extract_info(url, download=False)
            
            if not info:
                return jsonify({'error': 'Video not found'}), 404
            
            # ✅ ADDED: Check duration before processing
            duration = info.get('duration', 0)
            if not is_duration_allowed(duration):
                print(f"[PLAY REJECTED] Song too long: {duration}s")
                return jsonify({'error': 'Song exceeds maximum allowed duration (15 minutes)'}), 403
            
            # Get audio URL with improved selection
            audio_url = None
            formats = info.get('formats', [])
            
            # Strategy 1: Look for audio-only webm/opus formats
            audio_formats = [f for f in formats if 
                           f.get('acodec') != 'none' and 
                           f.get('vcodec') == 'none' and 
                           f.get('url') and
                           f.get('ext') in ['webm', 'm4a']]
            
            if audio_formats:
                # Sort by audio bitrate (highest first)
                audio_formats.sort(key=lambda x: x.get('abr', 0) or x.get('tbr', 0) or 0, reverse=True)
                audio_url = audio_formats[0].get('url')
                print(f"[PLAY] Selected audio-only format: {audio_formats[0].get('format_id')} ({audio_formats[0].get('ext')})")
            
            # Strategy 2: Fallback to any format with audio
            if not audio_url:
                for f in formats:
                    if f.get('acodec') != 'none' and f.get('url'):
                        audio_url = f.get('url')
                        print(f"[PLAY] Fallback format: {f.get('format_id')}")
                        break
            
            if audio_url:
                # Clean title
                title = info.get('title', 'Unknown')
                title = re.sub(r'\s*\(Official.*?\)', '', title, flags=re.IGNORECASE)
                title = re.sub(r'\s*\[.*?\]', '', title)
                title = title.strip()
                
                # Get thumbnail and uploader
                thumbnail = get_thumbnail_url(info)
                uploader = info.get('uploader', 'Unknown')
                
                # Cache the result
                audio_cache[video_id] = {
                    'url': audio_url,
                    'direct_url': audio_url,
                    'title': title,
                    'thumbnail': thumbnail,
                    'uploader': uploader,
                    'duration': duration,
                    'timestamp': time.time()
                }
                
                print(f"[PLAY] Got stream URL for {video_id} (Duration: {duration}s)")
                return jsonify({
                    'url': f'/stream/{video_id}',
                    'direct_url': audio_url,
                    'title': title,
                    'thumbnail': thumbnail,
                    'uploader': uploader,
                    'duration': duration
                })
            else:
                return jsonify({'error': 'No audio stream available'}), 404
                
    except Exception as e:
        print(f"[PLAY ERROR] {str(e)}")
        return jsonify({'error': 'Failed to get audio stream', 'details': str(e)}), 500

@app.route('/stream/<video_id>')
def stream(video_id):
    try:
        if video_id not in audio_cache:
            return jsonify({'error': 'Audio not available, please retry'}), 404
        
        cache_data = audio_cache[video_id]
        
        # ✅ ADDED: Double-check duration before streaming
        duration = cache_data.get('duration', 0)
        if not is_duration_allowed(duration):
            print(f"[STREAM REJECTED] Song too long: {duration}s")
            return jsonify({'error': 'Song exceeds maximum allowed duration (15 minutes)'}), 403
        
        # Check if cache is still valid
        if time.time() - cache_data['timestamp'] > CACHE_EXPIRY:
            return jsonify({'error': 'Stream expired, please retry'}), 410
        
        audio_url = cache_data['url']
        
        print(f"[STREAM] Proxying: {video_id} (Duration: {duration}s)")
        
        # Enhanced headers to mimic real browser
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'identity',
            'Connection': 'keep-alive',
            'Referer': 'https://www.youtube.com/',
            'Origin': 'https://www.youtube.com',
            'Sec-Fetch-Dest': 'audio',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'cross-site',
        }
        
        # Handle range requests for seeking
        range_header = request.headers.get('Range')
        if range_header:
            headers['Range'] = range_header
        
        # Stream the audio with proper buffering
        response = requests.get(audio_url, headers=headers, stream=True, timeout=30)
        
        def generate():
            try:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        yield chunk
            except Exception as e:
                print(f"[STREAM ERROR] {str(e)}")
        
        # Set proper response headers
        response_headers = {
            'Content-Type': response.headers.get('Content-Type', 'audio/webm'),
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, HEAD, OPTIONS',
            'Access-Control-Allow-Headers': 'Range, Content-Type',
            'Access-Control-Expose-Headers': 'Content-Length, Content-Range, Accept-Ranges',
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'Accept-Ranges': 'bytes'
        }
        
        if 'Content-Length' in response.headers:
            response_headers['Content-Length'] = response.headers['Content-Length']
        if 'Content-Range' in response.headers:
            response_headers['Content-Range'] = response.headers['Content-Range']
        
        return Response(
            stream_with_context(generate()),
            status=response.status_code,
            headers=response_headers
        )
        
    except Exception as e:
        print(f"[STREAM ERROR] {str(e)}")
        return jsonify({'error': 'Streaming failed', 'details': str(e)}), 500

@app.route('/trending')
def trending():
    try:
        trending_terms = [
            'top hits 2024', 'popular music 2024', 'trending songs 2024',
            'viral music 2024', 'billboard hot 100', 'latest hits 2024'
        ]
        
        term = random.choice(trending_terms)
        
        with yt_dlp.YoutubeDL(get_search_opts()) as ydl:
            result = ydl.extract_info(f"ytsearch15:{term}", download=False)
            
            # ✅ ADDED: Filter out long songs
            entries = filter_long_songs(result.get('entries', []))
            
            results = []
            for entry in entries:
                if entry and entry.get('id'):
                    thumbnail = get_thumbnail_url(entry)
                    
                    title = entry.get('title', 'Unknown')
                    title = re.sub(r'\s*\(Official.*?\)', '', title, flags=re.IGNORECASE)
                    title = re.sub(r'\s*\[.*?\]', '', title)
                    title = title.strip()
                    
                    results.append({
                        'id': entry.get('id'),
                        'title': title[:100],
                        'duration': entry.get('duration', 0),
                        'uploader': entry.get('uploader', 'Unknown')[:50],
                        'thumbnail': thumbnail,
                        'channel': entry.get('channel', 'Unknown')[:50]
                    })
            
            print(f"[TRENDING] Showing {len(results)} songs (filtered)")
            return jsonify({'results': results})
    except Exception as e:
        print(f"[TRENDING ERROR] {str(e)}")
        return jsonify({'results': []})

@app.route('/suggestions')
def suggestions():
    try:
        categories = [
            'hollywood popular songs',
            'top english songs 2024',
            'trending pop music',
            'viral songs 2024',
            'billboard top 40'
        ]
        
        all_results = []
        
        with yt_dlp.YoutubeDL(get_search_opts()) as ydl:
            for category in categories[:3]:
                try:
                    result = ydl.extract_info(f"ytsearch5:{category}", download=False)
                    
                    # ✅ ADDED: Filter out long songs
                    entries = filter_long_songs(result.get('entries', []))
                    
                    for entry in entries:
                        if entry and entry.get('id'):
                            thumbnail = get_thumbnail_url(entry)
                            
                            title = entry.get('title', 'Unknown')
                            title = re.sub(r'\s*\(Official.*?\)', '', title, flags=re.IGNORECASE)
                            title = re.sub(r'\s*\[.*?\]', '', title)
                            title = title.strip()
                            
                            all_results.append({
                                'id': entry.get('id'),
                                'title': title[:100],
                                'duration': entry.get('duration', 0),
                                'uploader': entry.get('uploader', 'Unknown')[:50],
                                'thumbnail': thumbnail,
                                'channel': entry.get('channel', 'Unknown')[:50]
                            })
                except Exception as e:
                    print(f"[SUGGESTION CATEGORY ERROR] {category}: {str(e)}")
                    continue
        
        random.shuffle(all_results)
        print(f"[SUGGESTIONS] Showing {min(len(all_results), 12)} songs (filtered)")
        return jsonify({'results': all_results[:12]})
        
    except Exception as e:
        print(f"[SUGGESTIONS ERROR] {str(e)}")
        return jsonify({'results': []})

@app.route('/similar/<video_id>')
def similar(video_id):
    """Get similar songs based on the current song's metadata"""
    try:
        # First, get info about the current song
        current_song_info = None
        
        # Check if we have it cached
        if video_id in audio_cache:
            current_song_info = {
                'title': audio_cache[video_id].get('title', ''),
                'uploader': audio_cache[video_id].get('uploader', '')
            }
        else:
            # Fetch fresh info
            try:
                with yt_dlp.YoutubeDL(get_search_opts()) as ydl:
                    url = f"https://www.youtube.com/watch?v={video_id}"
                    info = ydl.extract_info(url, download=False)
                    if info:
                        current_song_info = {
                            'title': info.get('title', ''),
                            'uploader': info.get('uploader', '')
                        }
            except:
                pass
        
        # Build smart search queries based on current song
        search_queries = []
        
        if current_song_info:
            title = current_song_info.get('title', '').lower()
            artist = current_song_info.get('uploader', '').lower()
            
            # Extract potential genre/mood keywords from title
            genre_keywords = {
                'pop': ['pop', 'catchy', 'mainstream', 'radio'],
                'rock': ['rock', 'guitar', 'band', 'alternative'],
                'rap': ['rap', 'hip hop', 'hiphop', 'beats'],
                'edm': ['edm', 'electronic', 'dance', 'remix', 'drop'],
                'indie': ['indie', 'alternative', 'underground'],
                'chill': ['chill', 'relax', 'lofi', 'calm', 'acoustic'],
                'party': ['party', 'club', 'upbeat', 'energetic'],
                'sad': ['sad', 'emotional', 'heartbreak', 'cry'],
                'romantic': ['love', 'romantic', 'romance', 'heart']
            }
            
            detected_genre = None
            for genre, keywords in genre_keywords.items():
                if any(keyword in title for keyword in keywords):
                    detected_genre = genre
                    break
            
            # If we have the artist, search for similar artists
            if artist and artist != 'unknown':
                search_queries.append(f"{artist} similar artists")
                search_queries.append(f"songs like {artist}")
            
            # If we detected a genre, use it
            if detected_genre:
                search_queries.append(f"{detected_genre} music 2024")
                search_queries.append(f"best {detected_genre} songs")
            
            # Extract main words from title
            title_words = title.split()
            meaningful_words = [w for w in title_words if len(w) > 3 and 
                              w not in ['official', 'video', 'music', 'audio', 'lyrics', 'with', 'feat', 'featuring']]
            
            if meaningful_words:
                search_queries.append(f"{' '.join(meaningful_words[:2])} similar songs")
        
        # Fallback generic searches
        if not search_queries:
            search_queries = [
                'top hits 2024',
                'popular music 2024',
                'trending songs',
                'viral music'
            ]
        
        # Pick 2 random search queries
        selected_queries = random.sample(search_queries, min(2, len(search_queries)))
        
        print(f"[SIMILAR] Searching with queries: {selected_queries}")
        
        all_results = []
        
        with yt_dlp.YoutubeDL(get_search_opts()) as ydl:
            for query in selected_queries:
                try:
                    result = ydl.extract_info(f"ytsearch8:{query}", download=False)
                    
                    # ✅ ADDED: Filter out long songs
                    entries = filter_long_songs(result.get('entries', []))
                    
                    for entry in entries:
                        if entry and entry.get('id') and entry.get('id') != video_id:
                            # Skip if it's from the same uploader
                            if current_song_info and entry.get('uploader', '').lower() == current_song_info.get('uploader', '').lower():
                                continue
                            
                            thumbnail = get_thumbnail_url(entry)
                            
                            title = entry.get('title', 'Unknown')
                            title = re.sub(r'\s*\(Official.*?\)', '', title, flags=re.IGNORECASE)
                            title = re.sub(r'\s*\[.*?\]', '', title)
                            title = title.strip()
                            
                            all_results.append({
                                'id': entry.get('id'),
                                'title': title[:100],
                                'duration': entry.get('duration', 0),
                                'uploader': entry.get('uploader', 'Unknown')[:50],
                                'thumbnail': thumbnail,
                                'channel': entry.get('channel', 'Unknown')[:50]
                            })
                except Exception as e:
                    print(f"[SIMILAR QUERY ERROR] {query}: {str(e)}")
                    continue
        
        # Remove duplicates by ID
        seen_ids = set()
        unique_results = []
        for item in all_results:
            if item['id'] not in seen_ids:
                seen_ids.add(item['id'])
                unique_results.append(item)
        
        # Shuffle and return
        random.shuffle(unique_results)
        print(f"[SIMILAR] Showing {min(len(unique_results), 15)} similar songs (filtered)")
        return jsonify({'results': unique_results[:15]})
        
    except Exception as e:
        print(f"[SIMILAR ERROR] {str(e)}")
        return jsonify({'results': []})

@app.route('/health')
def health():
    return jsonify({'status': 'ok', 'timestamp': time.time()})

if __name__ == '__main__':
    print("\n" + "="*60)
    print("Harmony Music Player - WITH 15-MINUTE DURATION LIMIT")
    print(f"⚠️  Maximum allowed song duration: {MAX_SONG_DURATION} seconds (15 minutes)")
    print("✅ Long songs will be filtered from all views")
    print("✅ Long songs cannot be played even via direct links")
    print("✅ Search results automatically exclude long songs")
    print("Server running on http://127.0.0.1:5000")
    print("="*60 + "\n")
    
    import os

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, threaded=True)