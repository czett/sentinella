use futures::future::{BoxFuture, FutureExt};
use hyper::{self, Body, Response, StatusCode, Uri};

use crate::{
    pointer,
    tlv::{self, Encodable},
    transport::http::{json_response, status_response, tlv_response, Status},
    Error, Result,
};

pub mod accessories;
pub mod characteristics;
pub mod identify;
pub mod pair_setup;
pub mod pair_verify;
pub mod pairings;

pub trait HandlerExt {
    fn handle(
        &mut self,
        uri: Uri,
        body: Body,
        controller_id: pointer::ControllerId,
        event_subscriptions: pointer::EventSubscriptions,
        config: pointer::Config,
        storage: pointer::Storage,
        accessory_database: pointer::AccessoryDatabase,
        event_emitter: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>>;
}

pub trait TlvHandlerExt {
    type ParseResult: Send;
    type Result: Encodable;

    fn parse(&self, body: Body) -> BoxFuture<std::result::Result<Self::ParseResult, tlv::ErrorContainer>>;
    fn handle(
        &mut self,
        step: Self::ParseResult,
        controller_id: pointer::ControllerId,
        config: pointer::Config,
        storage: pointer::Storage,
        event_emitter: pointer::EventEmitter,
    ) -> BoxFuture<std::result::Result<Self::Result, tlv::ErrorContainer>>;
}

#[derive(Debug)]
pub struct TlvHandler<T: TlvHandlerExt + Send + Sync>(T);

impl<T: TlvHandlerExt + Send + Sync> From<T> for TlvHandler<T> {
    fn from(inst: T) -> TlvHandler<T> {
        TlvHandler(inst)
    }
}

impl<T: TlvHandlerExt + Send + Sync> HandlerExt for TlvHandler<T> {
    fn handle(
        &mut self,
        _: Uri,
        body: Body,
        controller_id: pointer::ControllerId,
        _: pointer::EventSubscriptions,
        config: pointer::Config,
        storage: pointer::Storage,
        _: pointer::AccessoryDatabase,
        event_emitter: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>> {
        async move {
            let response = match self.0.parse(body).await {
                Err(e) => e.encode(),
                Ok(step) => match self.0.handle(step, controller_id, config, storage, event_emitter).await {
                    Err(e) => e.encode(),
                    Ok(res) => res.encode(),
                },
            };
            tlv_response(response, StatusCode::OK)
        }
        .boxed()
    }
}

pub trait JsonHandlerExt {
    fn handle(
        &mut self,
        uri: Uri,
        body: Body,
        controller_id: pointer::ControllerId,
        event_subscriptions: pointer::EventSubscriptions,
        config: pointer::Config,
        storage: pointer::Storage,
        accessory_database: pointer::AccessoryDatabase,
        event_emitter: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>>;
}

#[derive(Debug)]
pub struct JsonHandler<T: JsonHandlerExt + Send + Sync>(T);

impl<T: JsonHandlerExt + Send + Sync> From<T> for JsonHandler<T> {
    fn from(inst: T) -> JsonHandler<T> {
        JsonHandler(inst)
    }
}

impl<T: JsonHandlerExt + Send + Sync> HandlerExt for JsonHandler<T> {
    fn handle(
        &mut self,
        uri: Uri,
        body: Body,
        controller_id: pointer::ControllerId,
        event_subscriptions: pointer::EventSubscriptions,
        config: pointer::Config,
        storage: pointer::Storage,
        accessory_database: pointer::AccessoryDatabase,
        event_emitter: pointer::EventEmitter,
    ) -> BoxFuture<Result<Response<Body>>> {
        async move {
            match self
                .0
                .handle(
                    uri,
                    body,
                    controller_id,
                    event_subscriptions,
                    config,
                    storage,
                    accessory_database,
                    event_emitter,
                )
                .await
            {
                Ok(res) => Ok(res),
                Err(e) => match e {
                    Error::HttpStatus(status) => status_response(status),
                    _ => status_response(StatusCode::INTERNAL_SERVER_ERROR),
                },
            }
        }
        .boxed()
    }
}

pub(super) fn is_verified_session(controller_id: &pointer::ControllerId) -> bool {
    controller_id.read().map(|id| id.is_some()).unwrap_or(false)
}

pub(super) fn unauthorized_response() -> Result<Response<Body>> {
    let status = StatusCode::from_u16(470).expect("470 is a valid HTTP status code");
    let body = serde_json::to_vec(&serde_json::json!({ "status": Status::InsufficientPrivileges as i32 }))?;
    json_response(body, status)
}

#[cfg(test)]
pub(super) mod test_util {
    use std::sync::{Arc, RwLock};

    use async_trait::async_trait;
    use futures::lock::Mutex;
    use uuid::Uuid;

    use crate::{
        event::EventEmitter,
        pairing::Pairing,
        pointer,
        storage::{accessory_database::AccessoryDatabase, Storage},
        Config, Error, Result,
    };

    struct DummyStorage;

    #[async_trait]
    impl Storage for DummyStorage {
        async fn load_config(&self) -> Result<Config> {
            Err(Error::Io(std::io::ErrorKind::NotFound.into()))
        }
        async fn save_config(&mut self, _config: &Config) -> Result<()> {
            Ok(())
        }
        async fn delete_config(&mut self) -> Result<()> {
            Ok(())
        }
        async fn load_aid_cache(&self) -> Result<Vec<u64>> {
            Ok(vec![])
        }
        async fn save_aid_cache(&mut self, _aid_cache: &[u64]) -> Result<()> {
            Ok(())
        }
        async fn delete_aid_cache(&mut self) -> Result<()> {
            Ok(())
        }
        async fn load_pairing(&self, _id: &Uuid) -> Result<Pairing> {
            Err(Error::Io(std::io::ErrorKind::NotFound.into()))
        }
        async fn save_pairing(&mut self, _pairing: &Pairing) -> Result<()> {
            Ok(())
        }
        async fn delete_pairing(&mut self, _id: &Uuid) -> Result<()> {
            Ok(())
        }
        async fn list_pairings(&self) -> Result<Vec<Pairing>> {
            Ok(vec![])
        }
        async fn count_pairings(&self) -> Result<usize> {
            Ok(0)
        }
        async fn load_bytes(&self, _key: &str) -> Result<Vec<u8>> {
            Err(Error::Io(std::io::ErrorKind::NotFound.into()))
        }
        async fn save_bytes(&mut self, _key: &str, _value: &[u8]) -> Result<()> {
            Ok(())
        }
        async fn delete_bytes(&mut self, _key: &str) -> Result<()> {
            Ok(())
        }
    }

    pub(super) fn test_deps(
        controller_id: Option<Uuid>,
    ) -> (
        pointer::ControllerId,
        pointer::EventSubscriptions,
        pointer::Config,
        pointer::Storage,
        pointer::AccessoryDatabase,
        pointer::EventEmitter,
    ) {
        let event_emitter = Arc::new(Mutex::new(EventEmitter::new()));
        let accessory_database = Arc::new(Mutex::new(AccessoryDatabase::new(event_emitter.clone())));
        (
            Arc::new(RwLock::new(controller_id)),
            Arc::new(Mutex::new(Vec::new())),
            Arc::new(Mutex::new(Config::default())),
            Arc::new(Mutex::new(Box::new(DummyStorage))),
            accessory_database,
            event_emitter,
        )
    }
}
