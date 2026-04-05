import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from contextlib import contextmanager
from database.models import Base
from config import DATABASE_URL
from utils.logger import log

# Asegurar que el directorio data/ exista para SQLite
if DATABASE_URL.startswith("sqlite"):
    db_path = DATABASE_URL.replace("sqlite:///", "")
    os.makedirs(os.path.dirname(db_path) if os.path.dirname(db_path) else ".", exist_ok=True)

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30} if "sqlite" in DATABASE_URL else {},
    echo=False,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def init_db():
    """Crear todas las tablas si no existen."""
    Base.metadata.create_all(bind=engine)
    log.info("Base de datos inicializada correctamente.")


@contextmanager
def get_db() -> Session:
    """Context manager para obtener una sesión de DB."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception as e:
        db.rollback()
        log.error(f"Error en transacción DB: {e}")
        raise
    finally:
        db.close()
