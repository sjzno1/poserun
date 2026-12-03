"""Owner preferences are opt-outs; only deployment flags can grant a module."""
import sqlite3
from contextlib import closing
from flask import current_app, g

FLAGS = {'share_card': 'SHARE_CARD_ENABLED', 'export': 'EXPORT_ENABLED',
         'nutrition': 'NUTRITION_ENABLED', 'video_library': 'VIDEO_LIBRARY_ENABLED',
         'zones': 'ZONES_ENABLED', 'track': 'TRACK_MAP_ENABLED', 'training_plan': 'TRAINING_PLAN_ENABLED'}


class ModulePreferences:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS disabled_modules ('
                       'user_id INTEGER NOT NULL, module TEXT NOT NULL, PRIMARY KEY(user_id,module))')

    def disabled(self, uid):
        with closing(sqlite3.connect(self.path)) as db:
            return {row[0] for row in db.execute('SELECT module FROM disabled_modules WHERE user_id=?', (uid,))}

    def set_enabled(self, uid, module, enabled):
        with closing(sqlite3.connect(self.path)) as db, db:
            if enabled:
                db.execute('DELETE FROM disabled_modules WHERE user_id=? AND module=?', (uid, module))
            else:
                db.execute('INSERT OR IGNORE INTO disabled_modules VALUES (?,?)', (uid, module))

    def purge(self, uid):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DELETE FROM disabled_modules WHERE user_id=?', (uid,))


def module_enabled(module, deployment_flag=None):
    # Independently deployed companion features retain their own env ceiling.
    if not current_app.config[deployment_flag or FLAGS[module]]:
        return False
    user = getattr(g, 'current_user', None) or getattr(g, 'page_owner', None)
    if user is None:
        # Anonymous page shells expose no owner data; API auth is unchanged.
        return True
    if 'disabled_modules' not in g:
        g.disabled_modules = current_app.extensions['module_preferences'].disabled(user['id'])
    return module not in g.disabled_modules
